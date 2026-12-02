# Агенты

## Обзор

Агенты — это долгоживущие фоновые координаторы, которые слушают per-user канал
сигналов, выполняют задачи по одной и репортят завершение. Каждый агент
изолирован в своём процессе; tick-loop координатора управляет обнаружением,
диспатчем и агрегацией результатов.

## Ключевые компоненты

### Tick-loop координатора

Класс `Coordinator` (`core/agents/coordinator.py`) — один агент на пользователя:

```python
class Coordinator(__init__(user_id: UUID, session: AsyncSession)):
    async def run_one_tick(self) -> TickReport:
        # 1. Re-seed из agent_signal_channels (due tasks)
        # 2. Dispatch каждой due task в execution-engine
        # 3. Агрегация метрик (токены, http, stop reason)
        # 4. TickReport(tasks_completed, tokens_spent, ...)
```

**Тик**: каждые 30-60 сек (`COORDINATOR_TICK_INTERVAL_SECONDS`). Каждый тик:

1. **Re-seed** (line 69-79, `_reseed_from_db_enabled()`): SELECT из
   `agent_signal_channels` где `next_fire_at <= now()` и `status !=
   'quarantined'`, ORDER BY `next_fire_at ASC NULLS FIRST`.
2. **Dispatch**: для каждого канала вызывает `dispatch_task()`.
3. **Report**: агрегация `TickReport(tasks_completed, tokens_spent, http_calls,
   stopped_reason)`.

**Feature flag** (`_RESEED_FROM_DB_ENV`, line 66): обязательный для MT-14 (Bug 1
fix, инцидент 2026-04-24). Читает свежее на каждом тике (без кэша).

**Gap**: реализация `dispatch_task()` не показана.

### Re-seed

`core/agents/reseed.py` — read-only запрос:

```python
async def reseed_due_channels(
    user_id: UUID,
    session: AsyncSession,
) -> list[ChannelHandle]:
    # SELECT * FROM agent_signal_channels
    # WHERE next_fire_at <= now() AND status != 'quarantined'
    # AND (user_id = ? OR user_id IS NULL)  # MT-255 scoping
    # ORDER BY next_fire_at ASC NULLS FIRST
```

**ChannelHandle** (line 35-74): `id`, `user_id`, `agent_kind`, `next_fire_at`,
`status`, `config` (JSON).

**Оптимизация** (line 77-133): partial index
`ix_agent_signal_channels_next_fire_at_status` (миграция 2026_04_25_0003).

**Scoping** (MT-255): после миграции 0013 у каждой строки есть `user_id`. Откат
на `user_id IS NULL` для legacy single-tenant.

**Gap**: нет упорядочивания внутри миллисекунды.

### Виды агентов

Упомянуты, но полная документация отсутствует:

- `"job_runner"`: фетчит ranked jobs.
- `"scorer"`: LLM-инференс на пулах кандидатов.
- `"ingester"`: парсит резюме/CV, извлекает структуру.

**Gap**: enum видов и dispatch-таблица не показаны.

### Frontend

Агенты доступны через:

1. **Создание**: `POST /api/agents` (предположительно).
2. **Pause/resume**: PATCH (`status = 'paused'` / `'active'`).
3. **Delete**: hard-delete канала и расписаний.
4. **View**: GET с деталями, статусом, next fire time.

### Tick Reporting

`TickReport` и `SessionReport` (line 101-149) агрегируют метрики:

```python
@dataclass
class TickReport:
    tasks_completed: int
    tokens_spent: int
    http_calls: int
    stopped_reason: str | None  # "out_of_quota", "rate_limit", None

@dataclass
class SessionReport:
    ticks_completed: int
    total_tokens_spent: int
    total_http_calls: int
    mean_tokens_per_tick: float
    max_tokens_per_tick: int
```

Идёт в дашборды, аудит, биллинг.

## Жизненный цикл

1. **Create**: новая строка в `agent_signal_channels`.
2. **First tick**: координатор замечает на следующем re-seed, зовёт
   `dispatch_task()`.
3. **Pause**: `status = 'paused'` — пропуск на следующем re-seed.
4. **Resume**: `status = 'active'` — подхват на следующем re-seed.
5. **Delete**: hard-delete — никаких тиков, связанная работа дропается.

**Quarantine** (`status = 'quarantined'`): авто-изоляция при повторных провалах
(MT-14 circuit-breaker). Возврат — только вручную.

## Открытые вопросы

1. Маппинг `agent_kind` → handler.
2. Изоляция диспатченных задач (subprocess / thread / async task?).
3. Различение transient vs permanent failures, триггер карантина.
4. Frontend UI для редактирования `config`.
5. Путь миграции при добавлении нового вида агента.

## Связанные файлы

- `core/agents/coordinator.py` — tick loop, session management.
- `core/agents/reseed.py` (137 строк) — re-seed query, scoping.
- `core/db/models.py` — определение `agent_signal_channels`.
- `api/routes/agents.py` (предполагается) — REST CRUD.
