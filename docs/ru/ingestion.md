# Пайплайн ингеста HireEx

Этот документ описывает, как вакансии из внешних источников попадают в таблицу
`job_listings`.

## Обзор

Пайплайн ингеста забирает вакансии из двух семейств адаптеров (API ATS-бордов и
remote-фиды), дедупит, прогоняет
лёгкий LLM-префильтр и сохраняет канонические `JobListing`. Wave-оркестратор
диспатчит на несколько источников конкурентно (cap = 2), так что падение одного
не блокирует остальных.

## Адаптеры источников

Каждый адаптер регистрируется на импорте через `@register_source`
(`core/sources/registry.py:29-60`). Реестр опрашивается перед каждым циклом
ингеста (`core/sources/registry.py:83-97`).

Используются только официальные документированные эндпоинты: публичные API
ATS-бордов и опубликованные JSON/RSS-фиды. Ни один адаптер не логинится в
сторонний аккаунт, не управляет браузером и не обходит защиту от ботов. Каждый
запрос несёт честный User-Agent `HireEx/<version>`; `HIREEX_HTTP__CONTACT`
(URL или email, по умолчанию пусто) добавляет `(+<contact>)`, чтобы операторы
апстрима могли связаться с владельцем инстанса (`core/utils/user_agent.py`).

### 1. ATS Direct (`core/sources/ats_direct/`)

**Точки входа**: `GreenhouseAdapter`, `LeverAdapter`, `AshbyAdapter`,
`WorkableAdapter` (`adapter.py:52-180`).

Читает курируемый список slug'ов из `config/ats_companies.toml`
(`companies.py`) + DB-seed из `companies_seed` (MT-541). Без auth — все slug'и
public HTTP GET. Per-slug HTTP-ошибки логируются и пропускаются.

- **Загрузка slug'ов**: `load_companies_with_seed()` мерджит TOML-оверрайды с
  DB-строками. TOML побеждает.
- **Per-slug delay**: 1 сек база + jitter 0.5 сек против rate-limit
  phase-locking.
- **Парсеры**: один на ATS (`parse_greenhouse_job`, `parse_lever_job`, ...).

### 2. Remote-фиды (`core/sources/remote_rss/`)

**Точки входа**: `RemoteOKAdapter`, `WWRAdapter` (`adapter.py`).

Public RSS/JSON. Оба remote-only; адаптеры hardcode `work_type = "remote"`.

- **Remote OK**: публичный JSON API на `https://remoteok.com/remote-jobs.json`.
  Условия API требуют указывать Remote OK как источник и ставить ссылку на
  него. Адаптер подписывает источник "Remote OK" в каталоге источников и
  сохраняет собственную страницу вакансии на remoteok.com (поле `url` API) как
  `job_posting_url`, так что каждая вакансия ведёт обратно на Remote OK. При
  изменении отображения вакансий сохраните оба пункта.
- **WWR**: пять RSS per category (`remote-programming-jobs`, ...).

## Поток ингеста: `flows/ingest.py`

### Высокоуровневая логика

1. Загрузить кандидатский профиль для `user_id` (MT-04).
2. Опросить enabled источники (`get_enabled_adapters()`).
3. Для каждого источника — `fetch_jobs_from_source()` с query, location, limit
   юзера. Shared-fetch-кэш (Redis, 30-мин TTL) коллапсирует одинаковые запросы.
4. Нормализовать каждую строку: даты, ключевые слова, dedup-hash (SHA256 от
   "title | company | location" в NFKC casefold).
5. Upsert в `job_listings` с дедупом по `(source, external_id)`.
6. Чекпоинт ингеста (MT-256) для resumable state.
7. Promote agent-постингов (если включено).
8. Stats: `saved`, `filtered`, `failed`, `skipped`.

### Ключевые функции

- `fetch_jobs_from_source()` (`flows/ingest.py:200-280`).
- `normalize_job_listing()` (`flows/ingest.py:285-350`).
- `_save_jobs_to_db()` (`flows/ingest.py:450-520`): batch INSERT с `ON CONFLICT
  (source, external_id) DO NOTHING`.

### Стратегия дедупа

Колонка `dedup_hash` (`core/db/models.py:331-336`): SHA256(NFKC-casefold(`title
|company|location`)). Content-based семантический дедуп (MT-119) — строки с
одинаковым hash маркируются через `duplicate_of`. Primary-key дедуп — по
`(source, external_id)`.

**Семантический дедуп** (MT-119, миграция `2026_04_22_0005`):

1. После upsert сравнить `dedup_hash` со всеми существующими.
2. При cosine ≥ threshold — выставить `duplicate_of` и `score_reused_from`.
3. Не запускать LLM-скорер на дубликате (MT-311).

## Wave: `flows/ingest_wave.py`

**Цель**: диспатч на несколько источников конкурентно.

**Дизайн** (`flows/ingest_wave.py:1-80`):

- Перечисляет enabled источники.
- Семафор cap=2.
- Для каждого — `_ingest_one()` корутина → `ingest_jobs()`.
- Per-source исключения ловятся, конвертируются в `failed=1`. `asyncio.gather()`
  не short-circuit'ит.
- Aggregate stats; `per_source` для `/admin/monitoring`.

## Agent ingest bridge: `flows/agent_ingest.py`

**Цель**: промоушн строк из `agent_job_postings` в `job_listings` (A-15).

**Дизайн** (`flows/agent_ingest.py:1-50`):

- Source prefix: `agent_<source_channel>` (e.g. `agent_ats_greenhouse`).
- Дедуп по существующему UNIQUE индексу `(source, external_id)`.
- `promote_agent_postings_to_ingest()` → `PromotionReport(inserted,
  duplicates_skipped, failed)`.
- Kill switch: `[agent].enabled=false` → `PromotionReport(0,0,0)`.
- `promoted_ts` стэмпится независимо от исхода — permanent cross-source duplicate
  не ретраится бесконечно.

## LLM-префильтр: `flows/prefilter.py`

**Цель**: дешёвый LLM-классификатор отсыпает мусор в `filtered_jobs`.

**Pipeline**:

1. Загрузить unscored из `job_listings` (`prefilter_match_score IS NULL`).
2. Пропустить семантические дубликаты (`duplicate_of IS NOT NULL`) — антидабл.
3. Для каждого — `LLMPrefilter.classify()`.
4. Если "irrelevant" — переезд в `filtered_jobs`, `application_status =
   'irrelevant'`.
5. Иначе — `prefilter_match_score` на `job_listings` и дальше к scorer'у.

**Промпт**: `prompts/filter_job.md`.

## Скоринг

См. `docs/scoring.md`.

## Rate-limit и устойчивость

- **Вежливость к хостам**: ATS-адаптеры спят 1 сек (±0.5 сек jitter) между
  slug'ами; все запросы идут через shared-fetch-кэш ниже.
- **Shared-fetch caching**: два юзера с одинаковыми `(source, query, location,
  filters)` в окне 30 мин делят один upstream-запрос. Tunable
  `HIREEX_INGEST_SHARED_FETCH_TTL`; floor 60 сек.

## Чекпоинты: `core/checkpoint.py`

`IngestCheckpoint` (MT-256) трекает per-source state across restarts:
завершённые в этом цикле комбинации (query, location, filters). Чекпоинты переживают рестарты daemon'а.

## Запись в БД

Каждый адаптер возвращает список raw-dict'ов. Поток зовёт
`normalize_job_listing()` → `_save_jobs_to_db()`:

1. Upsert в `job_listings` по `(source, external_id)`.
2. Поля `JobListing`: `role_title`, `company_title`, `location`, `salary_min`,
   `salary_max`, `salary_currency`, `posting_date`, `description`, `url`,
   `source`, `external_id`, `search_query`, `search_location`, `dedup_hash`,
   `semantic_sim`, `duplicate_of`, `first_seen`, `last_seen`.

## Известные пробелы

1. **Семантический dedup-индекс**: `2026_04_22_0005` создаёт `duplicate_of` и
   `score_reused_from`, но точный cosine-threshold не вшит в `flows/ingest.py`.
2. **Agent signal channels**: проверьте `[agent].enabled=true` для bridge.
3. **Tavily**: `flows/ingest.py` импортирует `flows/agent_ingest.py`, но не
   зовёт Tavily напрямую. Точка интеграции — `core/agents/dispatch.py`.
