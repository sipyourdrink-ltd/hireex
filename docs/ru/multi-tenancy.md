# Multi-tenancy

HireEx — single-database multi-tenant SaaS. Одна Postgres, один Redis, один
ингест-пайплайн, один набор кэшей и per-user `(profile, scores, settings)` слайс
сверху. Этот документ — что шарится, что изолировано, и откуда берутся
гарантии.

## Shared vs isolated

Shared (одна строка, без `user_id`):

- `job_listings` — каноническая вакансия; ингестится один раз, используется
  всеми
- `companies_seed` — каталог ATS slug'ов
- `app_settings` — глобальные настройки
- `maintenance_runs` — audit-лог планировщика

Isolated (каждая строка несёт `user_id`):

- `users` — tenant identity
- `user_settings` — per-user knobs (source toggles, model, BYOK-ключи)
- `profiles` и `profile_embeddings` — кандидатский профиль и pgvector embedding
- `job_scores` — per-(user, job) scoring row, включая `score_reused_from`
- `agent_signal_channels`, `agent_job_postings` — per-user agent state
- `score_reuse_audit` — per-user shadow-mode delta
- `email_outbox` — per-user transactional email queue

Граница между ними — вопрос источника правды: этот факт одинаков для всех
(описание вакансии, slug компании) или варьируется per-user
(profile fit, ключ модели, score)?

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

## Лимиты

Лимиты одинаковы для всех пользователей. Это константы в `core/limits.py`:

| Лимит | Значение | Константа |
|---|---|---|
| Scoring-задач в очереди на пользователя в день | 200 | `DAILY_SCORING_JOBS` |
| Ручных triage refresh на пользователя в день | 24 | `DAILY_TRIAGE_REFRESHES` |
| Хранение `job_scores` | 180 дней | `SCORE_RETENTION_DAYS` |

Score-роуты применяют лимит скоринга через FastAPI-dependency
`api.deps.limits.consume_cap("score.rescore")`. Она инкрементит дневной счётчик
пользователя в Redis и, когда счётчик превышает лимит, отвечает 429 (Too Many
Requests) с заголовком `Retry-After` и телом `{"metric", "cap", "used"}`. Agent
ingest fan-out читает тот же счётчик и обрезает батч до остатка на день. У
роута triage refresh свой дневной счётчик. Если Redis недоступен, счётчики
работают fail-open.

## Per-user ключи моделей

BYOK (свой ключ) обязателен для LLM-вызовов от имени пользователя:
runtime-клиент использует собственный ключ OpenRouter пользователя
(`user_settings`) и никогда не переходит на ключ оператора. Пользователь платит
OpenRouter напрямую; HireEx не выпускает per-user суб-ключи, не держит кошелёк
и не берёт плату за вызовы моделей. См. `docs/ru/model-keys.md`.

## Per-user signal channels

Агенты (`docs/agent.md`) читают `agent_signal_channels` строки скоупом на
одного юзера. Re-seed — `WHERE user_id = :uid AND next_fire_at <= now() AND
status != 'quarantined'`. Глобального «agent runs for everyone» пути нет —
каждый тик оперирует ровно одним user'ом каналов.

## Кэши

Ключи Redis namespaced для избежания cross-user pollution:

- Rate-limit: `rl:{user_id}:{route}`
- Дневные счётчики: `hireex:cap:{user_id}:{yyyy-mm-dd}:{metric}` и
  `triage:refresh:{user_id}:{yyyy-mm-dd}`
- Tavily budget: `tav:{user_id}:{period}`
- Shared-fetch ingest: `ingest:fetch:{sha256(source|query|location|filters)}` —
  intentionally cross-user, чтобы два юзера, ищущих "remote staff engineer
  NYC" в одном окне 30 мин, делили upstream HTTP

Shared-fetch — единственный намеренно cross-user кэш. Возвращает те же raw
`JobListing` (которые не user-scoped) и никогда не возвращает scored или
filtered output — те деривации происходят per-user, post-cache.

## Retention

`retention_sweep` (ежедневно 03:00) удаляет строки `job_scores` старше 180 дней
(`core.limits.SCORE_RETENTION_DAYS`). Окно одинаково для всех пользователей.
Удаление идёт батчами в порядке `created_at`.

Shared `job_listings` не подпадает под per-user retention; у неё свой sweep по
`last_seen` для дропа постингов, никем не fetched 30+ дней.

## Имперсонация

Админы могут имперсонировать любого юзера (MT-503 / MT-935). Cookie
имперсонации меняет идентичность для request-chain'а, но `admin_audit` строка
записывает реального актора под `actor_user_id` — post-hoc accountability
переживает. `require_ultra_admin` уважает реального актора —
имперсонированная сессия не получает ultra-admin даже если имперсонируемый
имеет.

Админ-действия под имперсонацией пишут `admin_audit` с реальной
идентичностью — изменение, сделанное админом, видно в аудите.

## Удаление тенанта

`DELETE` на `users.id` каскадирует на каждую isolated-таблицу через FK,
включая сохранённый ключ модели в `user_settings`. Shared-строки (вакансии, slug'и компаний) переживают — они никогда не
принадлежали тенанту.

## Что вне multi-tenancy

Cron-планировщик не цикл'ит по юзерам — каждый крон global by design. Per-user
работа происходит внутри body, скоупом на одного юзера за раз.
`retention_sweep`, например, бегает раз в день и применяет одни и те же окна
к строкам каждого тенанта.

Координатор агента бегает один процесс per user (см. `docs/agent.md`), но
process-граница — только in-memory; нет per-user БД, контейнера или Redis.

## Privacy и data scope

Что покидает границу тенанта:

- LLM payload (job description + profile snippet) идёт в OpenRouter на ключе
  пользователя.
- Tavily search/crawl payload — в Tavily.
- Транзакционная почта — в Resend.

Что никогда не покидает:

- Полный JSON профиля (только snippet релевантный конкретному scoring-вызову
  выходит; остальное — в Postgres).
- Полный корпус job listings — только row, который скорится, выходит.

Полная таблица payload-scope — `docs/privacy-and-data.md`.
