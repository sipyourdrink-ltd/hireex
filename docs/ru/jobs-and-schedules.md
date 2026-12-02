# Джобы и расписания

Это инженерный референс к maintenance-планировщику HireEx. Простой обзор —
в `operator-guide.md`. Здесь — где определены джобы, как работает контракт
advisory-lock и как добавить новую джобу.

## Источник правды

`core/maintenance/scheduler.py::_job_specs()` возвращает immutable-кортеж
`JobSpec`-записей. Бутстрап планировщика (`start_scheduler()`) итерирует кортеж
и регистрирует каждую spec в `AsyncIOScheduler`. Добавление джобы = добавление
`JobSpec` в кортеж — другого места регистрации нет.

## Контракт JobSpec

```python
@dataclass(frozen=True, slots=True)
class JobSpec:
    name: str
    hour: str | None         # cron payload (None при minute_interval)
    minute: str | None
    second: str | None       # редко, только health_snapshot
    minute_interval: int | None  # для "каждые N мин"
    body: Callable[..., Awaitable[Any]]
    day_of_week: str | None = None  # "sun" для weekly, None для daily
```

`name` — каноничный идентификатор: попадает в `maintenance_runs.name`, в
админ-панель «Maintenance Flows» и в ключ advisory-lock'а
(`hashtext('maint:'||name)`). Переименование = свежий лок (ОК), но строки
аудита теряют join.

`body` должна быть async callable. Большинство принимают одну `AsyncSession`;
`cap_recycler` — исключение, принимает Redis-клиент (через `body_kwargs` из
runner closure).

## Кронтаб

Воспроизведено из `_job_specs()`. Время — UTC.

| name                  | trigger              | body module                                 |
| --------------------- | -------------------- | ------------------------------------------- |
| email_outbox          | каждую 1 мин         | `core.maintenance.email_outbox_worker`     |
| scheduler_heartbeat   | каждую 1 мин         | `core.maintenance.scheduler_heartbeat`     |
| health_snapshot       | каждые 5 мин         | `core.maintenance.health_snapshot`         |
| alert_dispatcher      | каждые 5 мин         | `core.maintenance.alert_dispatcher`        |
| score_lock_sweep      | каждые 5 мин         | `core.maintenance.score_locks`             |
| monthly_credit_refill | ежечасно :05         | `core.maintenance.monthly_credit`          |
| cap_recycler          | ежечасно :15         | `core.billing.caps`                        |
| verify_jobs_sweep     | каждые 6 ч в :05     | `core.maintenance.verify_jobs_sweep`       |
| billing_reconcile     | ежедневно 02:00      | `core.maintenance.billing_reconcile`       |
| retention_sweep       | ежедневно 03:00      | `core.maintenance.retention`               |
| techmap_resync        | вс 03:00             | `core.maintenance.techmap_resync`          |
| authorising_sweep     | ежедневно 03:45      | `core.maintenance.authorising_sweep`       |
| cost_canary           | ежедневно 04:30      | `core.maintenance.cost_canary`             |
| refresh_free_pool     | ежедневно 05:00      | `core.billing.free_pool`                   |

Free-pool worker, регистрируемый отдельно через
`core.maintenance.free_pool_worker.register_free_pool_job()`, бегает каждые
три часа + jitter; его расписание ко-локировано с реализацией, потому что
конфиг триггера динамический.

## Обоснование стаггера

MT-158 разнёс четыре ночных chain-джобы (retention -> authorising ->
cost_canary -> free_pool), чтобы медленный retention не наезжал на cost_canary
по `model_calls`. Spacing 03:00 / 03:45 / 04:30 / 05:00 поглощает 30-мин
проскальзывание retention.

`techmap_resync` — воскресенье 03:00, до retention, чтобы устаревший
`companies_seed` не палил 404-ретраи на закрытые компании всю неделю.

`verify_jobs_sweep` на :05 — вне :00 hourly chain (cap_recycler на :15, :05
свободен).

## Контракт advisory-lock

Каждая джоба бегает внутри `with_advisory_lock()`, который:

1. Открывает строку `maintenance_runs` (`ok = NULL`).
2. Зовёт `pg_try_advisory_xact_lock(hashtext('maint:'||name))`.
3. На неудаче лока: skip body, log `maint.skip reason=lock_held`, return
   `None`.
4. На успехе: run body, финалит строку с `ok=true` + `rows_touched` (или
   `ok=false` + `error` truncated до 8 KiB).

Postgres освобождает `xact`-флейвор advisory-lock'а на конце транзакции, так
что несколько реплик воркера никогда не отстреливаются дважды — вторая реплика
получает `False` от `pg_try_advisory_xact_lock` и no-op'ит чисто.

`lock_scope()` (MT-580) открывает явный `BEGIN`, чтобы advisory-lock пережил
body. Без него autocommit-engine (pgbouncer) релизнул бы lock сразу после
SELECT и пустил sibling-реплику racing body.

MT-153 добавил guard, который громко фейлит run если body коммитит mid-flow —
это ломает `xact_lock` инвариант, что позволило бы sibling-реплике дабл-дебитить
cost на следующем run'е.

## Misfire grace

APScheduler по умолчанию silently дропает misfire'ы. MT-158 поставил
`misfire_grace_time=900`, чтобы деплой в 03:25 не терял 03:00 retention —
следующий бут подхватит miss в течение 15 мин. Старее — всё ещё логируются, но
не ретраятся.

## Audit-строки

Колонки `maintenance_runs`:

- `id` — autoincrement primary key
- `name` — JobSpec name
- `started_at`, `finished_at` — UTC timestamps
- `ok` — `NULL` пока бежит, `true` на успехе, `false` на провале
- `rows_touched` — best-effort извлечение из return-value body
- `error` — первые 8 KiB exception-стринга при `ok = false`

Админ-панель «Maintenance Flows» читает эту таблицу. 1-минутный heartbeat
существует, чтобы панель различала «всё прошло чисто без rows touched» и
«api-worker завис» (MT-574).

## Добавление новой джобы

1. Имплементить body как `async def run_<name>(session: AsyncSession) -> Any`
   в `core/maintenance/<name>.py`. Возвращать `int` (rows touched) или объект
   с `rows_touched`-атрибутом.
2. Добавить `JobSpec` в `_job_specs()` с `body=run_<name>`. Слот, не racящий
   существующую цепочку.
3. Подтвердить, что джоба появляется в `maintenance_runs` после ребута.
   Advisory-lock срабатывает автоматически.
4. Если нужен Redis-клиент или другая non-session зависимость — добавить в
   switch `_resolve_body_call()` в `with_advisory_lock`.

Анти-паттерны:

- Не коммитить mid-body — MT-153 фейлит run.
- Не запускать одну джобу под двумя именами — lock keyed на name, две name = два
  лока = две реплики могут racing.
- Не пропускать запись в `maintenance_runs` — админ-панель ослепнет.
