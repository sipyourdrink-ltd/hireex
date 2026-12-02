# Архитектура

HireEx — это multi-tenant SaaS: одна кодовая база, одна Postgres, профили и
скоринг per-user, multi-tenant кошелёк и биллинг.

## Топология системы

```
                       ┌─────────────────────────┐
                       │  Адаптеры ингеста       │
                       │ ATS Direct (GH/Lever/   │
                       │ Ashby/Workable), RSS    │
                       └────────────┬────────────┘
                                    │
                                    v
                    ┌───────────────────────────┐
                    │   Asyncio + tenacity      │
                    └────────────┬──────────────┘
                                 │
                                 v
          ┌──────────────────────────────────────┐
          │   LLM-пайплайн (оркестрированный)    │
          │   Ingest → Prefilter → Score         │
          │   Дедуп, LLM-отсев, скоринг          │
          │   Списание, аудит                    │
          └──────┬───────────────────────────────┘
                 │
        ┌────────┴────────┐
        v                 v
   ┌─────────┐       ┌─────────┐
   │ FastAPI │       │ Next.js │
   │ api/    │       │ web/    │
   └────┬────┘       └────┬────┘
        └────────┬────────┘
                 │
         ┌────────────────┐
         │ Postgres +     │
         │ pgvector +     │
         │ Redis          │
         └────────────────┘
```

## Контейнерный деплой (docker-compose)

Caddy (опционально) → web (Next.js 16, port 3000) и api (FastAPI/Uvicorn, port
8000) → внутренняя сеть → db (Postgres 15), redis, опционально Qdrant.

Loopback-bind (`127.0.0.1` для Postgres/Redis, `docker-compose.yml:28-29`)
исключает случайную экспозицию.

## Слой ингеста (`core/sources/`)

Два семейства адаптеров, регистрируются через декоратор `@register_source`.
Вызываются только официальные эндпоинты (публичные API ATS-бордов,
опубликованные JSON/RSS-фиды); ни один адаптер не логинится в сторонний
аккаунт и не управляет браузером. Исходящие запросы несут `HireEx/<version>`
плюс опциональный контакт оператора из `HIREEX_HTTP__CONTACT`.

- **ATS Direct**: Greenhouse, Lever, Ashby, Workable. Ключи в
  `user_settings.source_credentials`.
- **Remote OK + We Work Remotely**: публичный JSON API Remote OK + RSS WWR,
  remote-only. Вакансии Remote OK сохраняют ссылку на remoteok.com, источник
  подписан "Remote OK" — этого требуют условия API.

**Реестр** (`core/sources/registry.py`): `get_enabled_adapters(user_id)` —
адаптеры по тогглам пользователя. Default-OFF: источник работает, только если
его включает `source_enabled` тенанта (или дефолты `core/settings_store.py`).

## Поток ингеста (`flows/ingest.py`, `flows/agent_ingest.py`)

Точка входа: `ingest_task(user_id, run_mode='auto')`.

1. **Fetch**: fan-out по адаптерам, нормализация.
2. **Shared-fetch TTL** (MT-235): два юзера с одинаковыми `(source, query,
   location)` в окне 30 мин делят один upstream-запрос (Redis-кэш). Тюнинг через
   `HIREEX_INGEST_SHARED_FETCH_TTL`.
3. **Дедуп**: `rapidfuzz.fuzz.token_set_ratio()` по title + company.
4. **Семантическая проверка** (опц.): эмбеддинг title + description, поиск через
   pgvector.
5. **Стоп-листы**: чёрный список компаний и regex-ов из настроек юзера.
6. **Запись**: upsert в `job_listings` (`status='ingested'`).
7. **Promote**: `promote_agent_postings_to_ingest()` подмешивает строки от агента.

Cache key: SHA256(`source, query, location, limit, filters_json`) с TTL 30 мин.

## Префильтр (`flows/prefilter.py`, `core/filters/llm_prefilter.py`)

Точка входа: `prefilter_task(user_id, limit=500, batch_size=50)`.

1. Загрузить `status='ingested'` из `job_listings`.
2. LLM-вызов на дешёвой модели (`claude-opus-4-mini`).
3. Промпт `prompts/filter_job.md` (5 корзин: strong-yes / yes / maybe / no /
   strong-no).
4. Записать `prefilter_score`, `prefilter_confidence`, `prefilter_reasoning`.
5. Ниже порога — soft-delete в `filtered_jobs`.

## Поток скоринга (`flows/score.py`)

Точка входа: `score_task(user_id)`.

1. **Load unscored**: `job_scores` где `is_in_flight=False` и `unified_score IS
   NULL`, lock через `SELECT … FOR UPDATE` на per-user mutex (MT-550).
2. **Цикл**:
   - Профиль через `get_candidate_profile_for_user(user_id)`.
   - Render `prompts/score_job.md` с `{{ job }}` + `{{ profile }}`.
   - **Reuse-check** (Pro/Plus): `core.scoring.reuse.find_donor()` — NN-поиск.
     При совпадении в live-режиме копировать скор, пропустить LLM, записать
     `score_origin='copied_from_user_<UUID>'`.
   - **LLM**: иначе вызвать `core.scoring.engine.JobScorer`, парсить JSON в
     Pydantic-схему.
   - **Wallet-гейт**: до LLM — `wallet.quote_call()`, при недостатке —
     `InsufficientFunds`.
   - **Persist**: через `core.scoring.with_quote.score_and_persist_with_wallet()`.
3. **Audit**: `match_score`, `penalty_score`, `risk_score`, `friction_score`,
   `unified_score`, `reasoning`, `tailoring_hint`, `score_origin`,
   `score_origin_similarity`, `model_used`, `cost_cents_actual`,
   `cost_cents_charged`.
4. **Cleanup**: разлочить.

**MT-550 per-user mutex**: `job_scores.is_in_flight`. Два юзера на одной JD не
блокируют друг друга.

**MT-07 reuse policy** (`core/scoring/per_user.py:reuse_policy()`): возвращает
`ReusePolicy` (live / shadow / off) per `(plan, has_byok, is_admin)`.

## Кошелёк и биллинг (`core/billing/wallet.py`, `core/billing/pricing.py`)

**Quote** (`wallet.quote_call(user_id, model, session)`):

- Lookup `model` в `CATALOG` (OpenRouter price + HireEx markup).
- `users.balance_cents` + `users.monthly_credit_cents`.
- Affordability: `balance + monthly_credit >= charged`.
- Plus на Pro-моделях: проверка `plus_pro_taster_remaining` (MT-25).
- Возвращает `WalletQuote(charged_cents, affordable, tier_min,
  pro_taster_remaining)`.

**Consume** (`wallet.consume_call(user_id, model, session, actual_cents_or)`):

- Атомарная транзакция (`SELECT … FOR UPDATE` на `users`).
- Debit, ledger, audit (`model_calls.status='completed'`).
- `ChargeReceipt`.

**Topup** (Lemonsqueezy webhook → `handle_order_created()`): подписка → webhook →
`wallet_ledger.operation='topup'`.

**Refund** (`core.scoring.with_quote.refund_call()`): LLM упал → возврат debit.

## Score-reuse (`core/scoring/reuse.py`)

**Profile embedding**: `embed_profile(profile) → Vector(384)` через
`build_profile_text()` (target role, skills, salary floor, visa) + BAAI/bge-
small-en-v1.5. Пишется в `users.profile_embedding`.

**Donor lookup** (`find_donor(user_id, job_id, session)`): SQL-запрос через
HNSW-индекс. Возвращает `DonorMatch` или `None`.

**Audit** (`score_reuse_audit`): shadow — would-have-been delta; live —
`score_origin='copied_from_user_<UUID>'`.

## API (`api/`)

**Main app** (`api/main.py`): FastAPI с lifespan-хуками. CORS:
`settings.web.public_origin` (prod) или `localhost:3000` (dev). Auth-middleware
на всём кроме `/healthz` + `/auth/*`. JSON-логи + Sentry.

**Роутеры**: `/jobs`, `/settings`, `/wallet`, `/rescore`, `/score`, `/agent`,
`/admin`, `/health`.

**Rate limiter**: token-bucket per user в Redis.

**Auth**: JWT bearer от GoTrue, claim `sub` → `user_id`.

## Веб (`web/src/app/`)

**Layout**: root + `[locale]/layout.tsx` (MT-170: SSR корректный `lang` + `dir`).

**Страницы**: `/jobs`, `/score/[id]`, `/settings/profile`, `/settings/sources`,
`/wallet`.

**Client state**: TanStack Query + Zustand. Dark-mode default.

## Схема БД (`core/db/models.py`)

**Таблицы**:

- `users` — `id` UUID, `email`, `plan`, `balance_cents`, `monthly_credit_cents`,
  `profile_embedding` Vector(384).
- `user_settings` — JSON конфиг.
- `job_listings` — `id`, `user_id` FK, `source`, `external_id`, `title`,
  `company`, `description`, `url`, `posted_at`, `dedup_hash`, `is_duplicate`,
  `is_in_flight`, `status`.
- `filtered_jobs` — soft-delete + `prefilter_score`, `prefilter_reason`.
- `job_scores` — per-(user, job): score-axes, `model_used`, `cost_cents_*`,
  `score_origin`, `score_origin_similarity`, `is_in_flight`.
- `model_calls` — LLM-аудит: `model`, токены, cost, `status`.
- `wallet_ledger` — `operation`, `amount_cents`, `balance_after_cents`.
- `score_reuse_audit` — shadow-delta.

**Индексы**: `(user_id, dedup_hash)`, `(user_id, job_id)`, HNSW на
`profile_embedding`.

## Поверхность агента (`core/agents/`)

**Coordinator** (`Coordinator`): boot + main loop (re-seed каналов если
`HIREEX_AGENT__RESEED_FROM_DB=true`, диспатч задач, метрики тиков). Per-task
бюджеты (Tavily, LLM-токены).

**Probes**: `RelevanceGateProbe`, `ClassifySignalProbe`,
`BootDecompositionProbe`, `ExtractCustomHtmlProbe`.

**Dispatch**: `dispatch_task()`.

**Quarantine + verify**: лог успехов/провалов, проверка инвариантов.

## Админ-пайплайн (`api/supervisor.py`)

Auto-cycle (если `HIREEX_AUTO_PIPELINE=1`): проверка статуса proc, старт при
idle/exited, ожидание exit, sleep на `interval` (30 мин ingest, 5 мин score),
цикл.

MT-231 replica safety:
`pg_try_advisory_lock(hashtext('supervisor:'+name))` — лидер на тик.

MT-250: пока admin-only, fan-out на всех — MT-251.

## Observability

JSON-логи (`core.observability.json_logging.py`), Sentry с workload-тегами
(api/worker/agent), Prometheus-метрики (`core.cache.proc_metrics`), trace-id
header (`api.middleware.trace_id.py`).

## Конфиг и секреты

**Env-переменные**: `HIREEX_INGEST_SHARED_FETCH_TTL` (1800 с),
`HIREEX_HTTP__CONTACT` (контакт в User-Agent, по умолчанию пусто),
`HIREEX_AUTO_PIPELINE`, `HIREEX_AGENT__RESEED_FROM_DB`, `OPENROUTER_API_KEY`,
`RESEND_API_KEY`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `REDIS_MAXMEMORY` (512 MB).

**Per-tenant** (`user_settings` JSON): `source_enabled`, `source_credentials`,
`billing.plus_pro_taster_quota`.

## Заметки по производительности

- **Concurrency**: asyncio-семафоры per адаптер.
- **Дедуп**: rapidfuzz O(n²) для n < 500 (in-memory).
- **Скоринг**: 2–5 сек на OpenRouter + 1 мс atomic-txn.
- **Pgvector HNSW**: ~1 мс на 10k доноров.
- **Lock contention**: per-user `is_in_flight` mutex.
