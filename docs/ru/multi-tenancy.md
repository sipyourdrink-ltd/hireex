# Multi-tenancy

HireEx — single-database multi-tenant SaaS. Одна Postgres, один Redis, один
ингест-пайплайн, один набор кэшей и per-user `(profile, scores, wallet)` слайс
сверху. Этот документ — что шарится, что изолировано, и откуда берутся
гарантии.

## Shared vs isolated

Shared (одна строка, без `user_id`):

- `job_listings` — каноническая вакансия; ингестится один раз, используется
  всеми
- `companies_seed` — каталог ATS slug'ов
- `pricing_config`, `payment_processors`, `payment_processor_products` —
  конфиг
- `app_settings` — глобальные настройки
- `maintenance_runs` — audit-лог планировщика

Isolated (каждая строка несёт `user_id`):

- `users` — tenant identity
- `user_settings` — per-user knobs (LinkedIn creds, source toggles, model)
- `profiles` и `profile_embeddings` — кандидатский профиль и pgvector embedding
- `job_scores` — per-(user, job) scoring row, включая `score_reused_from`
- `model_calls` — per-call audit (одна строка на LLM-вызов юзера)
- `wallet_ledger` — per-user wallet mutations
- `agent_signal_channels`, `agent_job_postings` — per-user agent state
- `score_reuse_audit` — per-user shadow-mode delta
- `email_outbox` — per-user transactional email queue

Граница между ними — вопрос источника правды: этот факт одинаков для всех
(описание вакансии, slug компании, цена плана) или варьируется per-user
(profile fit, баланс, score)?

## Идентичность

`users.id` — UUID primary key. Каждая isolated-таблица FK'ит против него.
JWT-bearer auth через GoTrue несёт claim `sub`, который мапится в `users.id`.
Роуты читают `current_user_id` через
`api.deps.auth.require_current_user_id` и инъектят его в каждый запрос.

## Гигиена cross-user запросов

Каждый isolated-запрос обязан фильтровать по `user_id`. Рабочее правило:

- Всегда передавать `user_id` в хелпер, никогда не запрашивать «для всех» по
  ошибке.
- SQLAlchemy text-bind-параметры с UUID-колонками должны использовать
  UUID-typed Python value (или явный `::uuid` cast) — `text("WHERE user_id =
  :uid")` со string-bind молча кастует на Postgres, но ломается под
  prepared-statement режимом pgbouncer (повторяющийся P0 — см. коммит
  `1df7b9d` для свеяривающего sweep'а).

`api.deps.scope` несёт хелперы, принимающие `user_id` и возвращающие per-user
query-предикаты — call-sites не дублируют фильтр.

## Plan tier checks

`core.billing.plans.at_least(actual, required)` — компаратор ранков. Роуты,
гейтящие на тариф, используют `api.deps.plans.require_plan(Plan.PLUS)` как
FastAPI-dependency. Dependency читает `users.plan` и поднимает 402 на
mismatch'е.

Plan tier и баланс кошелька проверяются независимо. Pro с пустым кошельком
имеет Pro-tier на free-моделях; только платные модели триггерят wallet-чек.

## Per-user OpenRouter sub-keys

`core/billing/openrouter_keys.py` provisions один OpenRouter sub-key per user
(label `hireex-u-{uid_hex}`). Вызовы юзера идут через этот sub-key, и сам
OpenRouter форсит per-user spend-лимиты как defence-in-depth поверх
wallet-debit. Sub-keys ревокуются на удалении юзера.

BYOK поддерживается: при пользовательском OR-ключе runtime-клиент использует
его и пропускает master-sub-key путь. Wallet-debit при BYOK — ноль (юзер
платит OpenRouter напрямую).

## Per-user signal channels

Агенты (`docs/agent.md`) читают `agent_signal_channels` строки скоупом на
одного юзера. Re-seed — `WHERE user_id = :uid AND next_fire_at <= now() AND
status != 'quarantined'`. Глобального «agent runs for everyone» пути нет —
каждый тик оперирует ровно одним user'ом каналов.

## Кэши

Ключи Redis namespaced для избежания cross-user pollution:

- Rate-limit: `rl:{user_id}:{route}`
- Wallet caps: `cap:{user_id}:{cap_name}`
- Tavily budget: `tav:{user_id}:{period}`
- Shared-fetch ingest: `ingest:fetch:{sha256(source|query|location|filters)}` —
  intentionally cross-user, чтобы два юзера, ищущих "remote staff engineer
  NYC" в одном окне 30 мин, делили upstream HTTP

Shared-fetch — единственный намеренно cross-user кэш. Возвращает те же raw
`JobListing` (которые не user-scoped) и никогда не возвращает scored или
filtered output — те деривации происходят per-user, post-cache.

## Retention

`retention_sweep` (ежедневно 03:00) удаляет строки старше плана `retention_days`
(Free 7, Plus 30, Pro 180). Sweep — per-user: один DELETE per tenant скоупом
по `user_id` и `created_at`.

Shared `job_listings` не подпадает под per-user retention; у неё свой sweep по
`last_seen` для дропа постингов, никем не fetched 30+ дней.

## Имперсонация

Админы могут имперсонировать любого юзера (MT-503 / MT-935). Cookie
имперсонации меняет идентичность для request-chain'а, но `admin_audit` строка
записывает реального актора под `actor_user_id` — post-hoc accountability
переживает. `require_ultra_admin` уважает реального актора —
имперсонированная сессия не получает ultra-admin даже если имперсонируемый
имеет.

Wallet-операции под имперсонацией используют кошелёк имперсонируемого, но
пишут `admin_audit` с реальной идентичностью — refund админом виден в аудите.

## Удаление тенанта

`DELETE` на `users.id` каскадирует на каждую isolated-таблицу через FK.
OpenRouter sub-key для этого юзера ревокуется отдельно handler'ом удаления.
Shared-строки (вакансии, slug'и компаний) переживают — они никогда не
принадлежали тенанту.

## Что вне multi-tenancy

Cron-планировщик не цикл'ит по юзерам — каждый крон global by design. Per-user
работа происходит внутри body, скоупом на одного юзера за раз.
`monthly_credit_refill`, например, бегает hourly но итерирует множество
юзеров, чей billing-cycle anniversary попал в последний час.

Координатор агента бегает один процесс per user (см. `docs/agent.md`), но
process-граница — только in-memory; нет per-user БД, контейнера или Redis.

## Privacy и data scope

Что покидает границу тенанта:

- LLM payload (job description + profile snippet) идёт в OpenRouter.
- Tavily search/crawl payload — в Tavily.
- Транзакционная почта — в Resend.
- Метаданные платежей — в активный payment-процессор (Lemon Squeezy или его
  преемник под MT-947).

Что никогда не покидает:

- Полный JSON профиля (только snippet релевантный конкретному scoring-вызову
  выходит; остальное — в Postgres).
- Wallet ledger.
- `model_calls` audit-таблица.
- Полный корпус job listings — только row, который скорится, выходит.

Полная таблица payload-scope — `docs/privacy-and-data.md`.
