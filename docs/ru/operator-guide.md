# Руководство оператора

Входная точка для оператора HireEx на простом языке. Если вы не открывали
админку неделю и не знаете, с чего начать — начните отсюда. В системе три
подвижные части, важные для денег: платные пользователи (доход), LLM-вызовы и
почта/веб-поиск (расходы), и набор фоновых джоб, которые держат данные свежими
(операции). Остальное — детали реализации.

## Что приносит деньги

HireEx зарабатывает на трёх продуктовых поверхностях.

### Подписки: Plus и Pro

Планы определены в `core/billing/plans.py:105` (`DEFAULT_PLANS`). Числа ниже —
дефолты из кода; живые значения для каждого плана берутся из таблицы
`pricing_config`, когда заданы админ-оверрайды (см. «Где что настраивается» →
/admin/plans).

| План | Цена (USD/мес) | Ранкованных вакансий/день | Месячный LLM-кредит (USD) | Хранение (дней) |
| ---- | -------------- | ------------------------- | ------------------------- | --------------- |
| Free | 0              | 3                         | 0                         | 7               |
| Plus | 9              | 30                        | 5                         | 30              |
| Pro  | 29             | без лимита                | 25                        | 180             |

`monthly_credit_cents` — бюджет на LLM, который вы предоплачиваете от имени
пользователя. Переносится до 3× гранта (`monthly_credit_rollover_cap_cents`,
`core/billing/plans.py:96`); на Free кредита и переноса нет.

Маржа на Plus ≈ $9 − $5 кредита − комиссия процессора − доля инфры. Pro ≈
$29 − $25 − те же расходы. Маржа на одного человека маленькая — модель опирается
на то, что большинство не выбирают кредит до конца, и что Pro покупают
пополнения.

### Пополнения (разовые кредиты в кошелёк)

Plus и Pro могут докупить кредит на фиксированные суммы. Варианты определены в
каталоге процессора (сегодня — Lemon Squeezy; провайдер-агностично по MT-947 —
см. «Webhooks»). Пополнения — чистая маржа минус комиссия процессора.

### Nerd Pack (аддон)

Опциональный аддон для технически подкованной аудитории. Открывает read-only
инженерные поверхности (сырой расклад скоринга, дебаг ингеста, аудит вызовов
моделей) без операторских ручек. Цена живёт в `pricing_config`; это под-флаг,
а не четвёртый тариф.

## Что съедает деньги

HireEx платит четырём апстримам. Следить за ними в этом порядке.

### OpenRouter — счёт за LLM

Каждый платный скоринг идёт через OpenRouter. Каталог цен в
`core/billing/pricing.py:55` (`CATALOG`) несёт дефолтную накрутку 5x над rack
(`DEFAULT_MARKUP = 5.0`, `core/billing/pricing.py:25`). Бесплатные модели — 0.
Минимум накрутки проверяется на бутстрапе через
`assert_charged_meets_markup_floor()` и в `tests/unit/test_pricing_drift.py`.

Убегающие расходы ловит ежедневный cost-canary в
`core/maintenance/cost_canary.py`. Сравнивает 7-дневное окно
`sum(cost_cents_actual) - sum(cost_cents_charged)` и срабатывает когда:

- один день превышает `cost_canary_threshold_cents` (по умолчанию 100 ≈ $1)
- 7-дневная сумма превышает `cost_canary_cumulative_threshold_cents`
  (по умолчанию 500 ≈ $5)

При срабатывании канарейки приходит CRITICAL в логи, строка `admin_audit`
вида `cost_runaway_klaxon`, и письмо Resend на операторский алиас. Стандартный
рецепт восстановления — `dev/runbooks/cost-runaway-incident.md`.

### Resend — транзакционная почта

Magic-link логины идут через собственный SMTP GoTrue; продуктовые письма
(дневной шортлист, биллинг-чеки, алерты) — через Resend через
`core/admin/email_client.py` и таблицу `email_outbox`, которую раз в минуту
дренирует крон `email_outbox`. Бесплатный лимит Resend — 100 отправок/день,
ради этого и существует поминутный дренаж.

Два пайплайна, разные ключи: GoTrue magic-link использует один Resend-ключ;
транзакционный outbox — другой. Если логины приходят, а транзакционная почта
нет — проверьте, что `RESEND_API_KEY` совпадает с `RESEND_SMTP_PASS_HIREEX`.

### Tavily — веб-исследование (аддон)

Используется агентом для поиска и краулинга. Бюджет на пользователя трекается
в Redis. Подробности в `docs/tavily.md`.

### Комиссии платёжного процессора

Lemon Squeezy был исходным процессором. По MT-947 биллинг-слой стал
провайдер-агностичным — контракт адаптера в `core/billing/processors/base.py`,
реестр в `core/billing/processors/registry.py:58` (`REGISTRY`). У LemonSqueezy
комиссия примерно 5% + 50¢ за транзакцию. Переключить процессор — через
/admin/webhooks. Миграция в
`core/db/migrations/versions/2026_05_01_0002_payment_processors.py` посеяла
строку LemonSqueezy из существующих env-переменных, чтобы продакшен не остался
без процессора ни на секунду.

## Что когда бегает

Maintenance-джобы определены в `core/maintenance/scheduler.py:77`
(`_job_specs()`). Все они работают внутри контейнера `api-worker` под Postgres
advisory lock — две реплики никогда не отстреливают одну джобу дважды. Полный
список:

| Джоба                 | Частота                | Что делает                                |
| --------------------- | ---------------------- | ----------------------------------------- |
| email_outbox          | каждую 1 мин           | Дренаж `email_outbox` в Resend            |
| scheduler_heartbeat   | каждую 1 мин           | Liveness-пинг в `maintenance_runs`        |
| health_snapshot       | каждые 5 мин           | Снапшот пробников в таблицу дашборда      |
| alert_dispatcher      | каждые 5 мин           | Пуш админ-алертов из последнего тика      |
| score_lock_sweep      | каждые 5 мин           | Освобождение `is_in_flight` claim'ов      |
| monthly_credit_refill | ежечасно :05           | Пополнение кредита по биллинг-циклу       |
| cap_recycler          | ежечасно :15           | Сброс дневных Redis-капов после полуночи  |
| verify_jobs_sweep     | каждые 6 ч в :05       | HEAD/GET-проверка живости URL вакансий    |
| billing_reconcile     | ежедневно 02:00 UTC    | Свеяривает активные подписки процессора   |
| retention_sweep       | ежедневно 03:00 UTC    | Удаляет данные старше плана пользователя  |
| techmap_resync        | вс 03:00 UTC           | Перетаскивает `companies_seed`            |
| authorising_sweep     | ежедневно 03:45 UTC    | Двигает зависшие «authorising» в терминал |
| cost_canary           | ежедневно 04:30 UTC    | Ловит убегающие расходы (klaxon)          |
| refresh_free_pool     | ежедневно 05:00 UTC    | Пере-ранжирует топ бесплатных моделей OR  |
| free_pool_worker      | каждые 3 ч ± jitter    | Пробит free-модели OR, пишет Redis-pool   |

Free-pool worker (MT-941) в `core/maintenance/free_pool_worker.py:310`
(`register_free_pool_job`) бегает каждые 3 ч с 10-минутным jitter; забирает
топ-15 бесплатных моделей у OpenRouter, прогоняет каждую через три референс-
промпта, пишет квалифицированный топ-5 в Redis под ключом `free_model_pool:v2`.
Runtime-хелперы откатываются на захардкоженную цепочку в
`core/llm/free_pool/runtime.py:44` (`_HARDCODED_CHAIN`), если ключ отсутствует.

Кронтаб — единственный источник правды. Если джобы нет в `_job_specs()`, она
не работает. Подтвердить, что джоба реально стрельнула, можно в панели
/admin/maintenance — она читает таблицу `maintenance_runs`.

## Где что настраивается

Пять админ-табов покрывают почти всё, к чему вам надо прикасаться.

### /admin/plans — Планы и цены

Читает/пишет `pricing_config`. Строка на slug плана перекрывает дефолты из
`DEFAULT_PLANS`. На успешной записи роут инвалидирует процесс-локальный кэш
планов (`invalidate_plan_cache()` в `core/billing/plans.py:258`), так что
изменения видны на следующем запросе — без редеплоя.

### /admin/webhooks — Платёжные процессоры

Читает/пишет `payment_processors` и `payment_processor_products`. CRUD по
процессорам — в админ-API биллинга (MT-947 фаза 3). Переключить активный
процессор через `POST /admin/billing/processors/{slug}/activate`, который
делает атомарный UPDATE так, что ровно одна строка несёт `is_active = TRUE`.
Прежде чем переключать — проверьте параллельным health-пробом.

### /admin/settings — Настройки

Читает/пишет `app_settings`. Строка на ключ; миграции для нового флага не
нужны. Чувствительные ключи (API-токены, секреты процессоров) хранятся
зашифрованными at rest. У большинства env-конфигов есть оверрайд в
`app_settings`; оверрайд побеждает.

### /admin/pricing — Калькулятор маржи

Поверхность для минимума накрутки каталога, форсимого в
`core/billing/pricing.py`. Дефолт 5.0× от rack-ставки OpenRouter, округление
UP до целого цента. Сдвиг минимума пересчитывает per-model цены; runtime-
инвариант `assert_charged_meets_markup_floor()` блокирует сохранение, если
хоть одна модель ушла бы ниже минимума.

### /admin/users — Пользователи и кошельки

Поиск, имперсонация, операции с кошельком. Имперсонация подменяет идентичность
в цепочке запросов (MT-503/MT-935) — реальный актор сохраняется в `admin_audit`.
Операции с кошельком: ручные пополнения, рефанды (атомарное зачисление в той
же транзакции), разовые гранты кредита.

## Когда что-то ломается

Четыре формы алертов покрывают ~80% реального продакшен-шума.

### Free-pool worker молчит

Симптом: строки `free_pool_worker` перестали появляться в `maintenance_runs`,
или у каждого free-пользователя скоринг падает с тостом «нет доступной
бесплатной модели». Фикс: проверьте, что контейнер воркера живой; если да — что
management-ключ OpenRouter не ротировали (см. ниже); если оба ОК — рестартните
воркера, чтобы `register_free_pool_job()` отработал заново.

### Cost canary сработала

Симптом: строка `cost_runaway_klaxon` в `admin_audit` плюс письмо на
операторский алиас. Фикс: открыть `dev/runbooks/cost-runaway-incident.md`.
Стандартный рецепт — найти юзера, генерирующего unfunded-вызовы (обычно —
застрявшая рассинхронизация между rack-ценой OpenRouter и строкой
`pricing_config`), приостановить дальнейший биллинг для него и поправить
строку каталога.

### Деплой завис на alembic 2-heads

Симптом: деплой падает на шаге миграций с «multiple heads detected». Фикс:
создать `revision --merge head1 head2` без операций и закатать как merge-узел.
Свежий пример: `core/db/migrations/versions/2026_05_01_*` для разделения
outbox / model-version.

### Management-ключ OpenRouter ротировали

Симптом: каждый BYOK или sub-key вызов отваливается с 401. Фикс: ротировать
env-переменную `HIREEX_LLM__OPENROUTER_MANAGEMENT_KEY` (и совпадающий
оверрайд в `app_settings`, если он есть), редеплоить контейнеры `api` и
`worker` и прогнать повторное провижининг-выметание, чтобы sub-ключи
пользователей создались заново под новый мастер.

## Архитектурный обзор

End-to-end путь одного платного скоринг-запроса: запрос → скоринг → кошелёк →
аудит. Порядок чтения совпадает с порядком исполнения в коде.

```
HTTP POST /api/score
   |
   v
flows/score.py:867  score_jobs(user_id=...)
   |  per-user gating, резолв профиля, пин модели
   v
core/billing/wallet.py:356  quote_call(model, user_id)  -> ChargedQuote
   |  валидирует тариф + minimum markup + баланс
   v
core/llm/openrouter.py    HTTP-вызов в OpenRouter
   |  free-pool fallback в core/llm/free_pool/runtime.py:219
   v
core/billing/wallet.py:538  consume_call(...)
   |  атомарно: декремент (monthly_credit -> wallet_balance),
   |  INSERT model_calls, INSERT wallet_ledger, INSERT job_scores
   v
core/admin/audit.py:94  строка admin_audit (актор имперсонации, дельта)
```

Ключевые инварианты:

- `pg_try_advisory_xact_lock` на `wallet:{user_id}` сериализует параллельные
  корутины `consume_call` для одного пользователя
  (`core/billing/wallet.py:188`).
- Скоринг короткозамыкается для админ-персон в `flows/score.py:903`, чтобы
  админ-профили никогда не палили платные LLM-циклы.
- Per-user агенты (только Pro) тикают через `core/agents/coordinator.py:432`
  (`run_one_tick`). Каждый тик уважает `TickBudget` (wall-time, токены,
  HTTP-вызовы) и эмитит `TickReport` для /admin/agent-monitor.
- Ингест — fan-out по адаптерам, зарегистрированным через
  `core/sources/registry.py`: `ats_direct/` (Greenhouse, Lever, Ashby,
  Workable) и `remote_rss/` (Remote OK, We Work Remotely). Пайплайн идёт через
  `flows/ingest.py` (`ingest_jobs`)
  и передаёт в `flows/prefilter.py` для LLM-drop стадии перед скорингом.

## Где найти ключи

У каждого секрета есть цепочка: env → строка `app_settings` → дефолт в коде.
Для чувствительных кредов оверрайд из `app_settings` побеждает.

| Что                       | Env                                      | Оверрайд в UI            |
| ------------------------- | ---------------------------------------- | ------------------------ |
| OpenRouter master         | `HIREEX_LLM__OPENROUTER_MANAGEMENT_KEY`  | /admin/settings          |
| Resend transactional      | `RESEND_API_KEY`                         | /admin/settings          |
| Resend SMTP               | `RESEND_SMTP_PASS_HIREEX`                | только env               |
| Tavily                    | `HIREEX_TAVILY__API_KEY`                 | /admin/settings          |
| LemonSqueezy API          | `HIREEX_BILLING__API_KEY`                | /admin/webhooks → адаптер|
| LS webhook secret         | `HIREEX_BILLING__WEBHOOK_SECRET`         | /admin/webhooks → адаптер|
| Cost-canary daily         | `HIREEX_BILLING__COST_CANARY_THRESHOLD_CENTS` | /admin/settings     |
| Cost-canary cumulative    | `HIREEX_BILLING__COST_CANARY_CUMULATIVE_THRESHOLD_CENTS` | /admin/settings |
| Agent loop kill           | `HIREEX_AGENT__RESEED_FROM_DB`           | только env (rollback)    |

Полная схема — `core/config.py`. Новые процессоры приносят свои env-ключи под
префиксом `HIREEX_BILLING__<PROCESSOR>__*` и появляются в форме
/admin/webhooks как только миграция засеет строку в `payment_processors`.

## Где живут инженерные доки

Когда нужна детализация глубже этого обзора — спускайтесь по сайдбару:

- `index.md` — что такое HireEx + общая петля
- `getting-started.md` — установка, бутстрап тенанта, настройка источников
- `architecture.md` — полный референс компонентов и поток данных
- `configuration.md` — каждая env-переменная и settings-ключ
- `ingestion.md` — пайплайн четырёх адаптеров и дедуп
- `scoring.md` — per-user скоринг и short-circuit повторного использования
- `jobs-and-schedules.md` — таблица кронов и что трогает каждая джоба
- `wallet-and-billing.md` — примитивы кошелька, планы, процессоры
- `agent.md` — фоновые агенты и каналы сигналов
- `multi-tenancy.md` — гарантии изоляции per-user
- `privacy-and-data.md` — что остаётся внутри тенанта, что уходит наружу
- `tavily.md` — интеграция Tavily

Если что-то здесь расходится с кодом — кодовая база источник правды, доку
надо обновить.
