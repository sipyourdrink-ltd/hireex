# Конфигурация

Конфиг HireEx живёт в трёх слоях:

1. **Operator-level** — env-переменные в `.env` и GitHub Secrets, читаются
   `core/config.py`.
2. **Per-user** — таблица `user_settings`, читается `core/settings_store.py`.
3. **Runtime admin** — флаги и тогглы в таблице `app_settings`.

---

## Operator-level (core/config.py)

Префикс `HIREEX_`, двойной underscore для вложенных полей
(`HIREEX_DATABASE__URL` → `DatabaseSettings.url`). Полный референс — все
`BaseSettings` в `core/config.py`.

### Database

| Переменная | Default | Назначение |
|---|---|---|
| `HIREEX_DATABASE__URL` | `postgresql+asyncpg://...` | Runtime DSN (app_user, RLS) |
| `HIREEX_DATABASE__MAINTENANCE_URL` | *(опц.)* | Привилегированный DSN для миграций (app_admin, BYPASSRLS) |
| `HIREEX_DATABASE__ECHO` | `false` | Лог SQL в stderr |
| `HIREEX_DATABASE__POOL_SIZE` | `10` | Pool size для FastAPI |
| `HIREEX_DATABASE__MAX_OVERFLOW` | `20` | Max overflow |
| `HIREEX_DATABASE__SCORE_POOL_SIZE` | `30` | Больший пул для скоринга |
| `HIREEX_DATABASE__SCORE_MAX_OVERFLOW` | `30` | Overflow для скоринга |
| `HIREEX_DATABASE__POOL_TIMEOUT_SECONDS` | `10` | Timeout ожидания соединения |

### Redis

| Переменная | Default | Назначение |
|---|---|---|
| `REDIS_URL` | `redis://localhost:6379/0` | Cache + RQ (DB 0 кэш, DB 3 RQ) |

### OpenRouter (единственный LLM-провайдер; ADR-002)

| Переменная | Default | Назначение |
|---|---|---|
| `OPENROUTER_API_KEY` | *(обязат.)* | Master scoring key |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | Endpoint |
| `OPENROUTER_MODEL_DEFAULT` | `inclusionai/ling-2.6-flash:free` | Дефолтная модель |
| `OPENROUTER_MODEL_FALLBACK` | `openai/gpt-oss-120b:free` | Fallback |
| `OPENROUTER_PREFILTER_MODEL` | `openai/gpt-oss-20b:free` | Pre-filter |
| `OPENROUTER_MANAGEMENT_KEY` | *(обязат. при per-user keys)* | OR Management API key |
| `OPENROUTER_FALLBACK_CHAIN_MAX_BILLABLE_CENTS` | `5` | Cap на цепочку fallback'ов |

### Authentication (GoTrue magic links)

| Переменная | Default | Назначение |
|---|---|---|
| `HIREEX_AUTH__JWT_SECRET` | *(обязат.)* | 32+ байт base64; **должен совпадать** с `GOTRUE_JWT_SECRET` |
| `HIREEX_AUTH__GOTRUE_URL` | `http://auth:9999` | Внутренний URL GoTrue |
| `HIREEX_PUBLIC_ORIGIN` | `http://localhost:3000` | User-facing URL развёртывания для login + CORS |
| `HIREEX_AUTH__COOKIE_NAME` | `hireex-session` | Имя session-cookie |
| `HIREEX_AUTH__COOKIE_DOMAIN` | *(пусто — host-only cookie)* | Cookie domain; задавать (например, `.example.com`) только при общем родительском домене |
| `HIREEX_ADMIN__ULTRA_ADMINS` | `[]` | JSON-список email ultra-admin; пусто — ultra-admin нет |
| `HIREEX_AUTH__COOKIE_SECURE` | `true` | HTTPS-only cookies |

### Resend (transactional email)

Используйте свой аккаунт Resend и отправителя на подтверждённом домене. Без `RESEND_API_KEY` и `RESEND_FROM` письма не отправляются.

| Переменная | Default | Назначение |
|---|---|---|
| `RESEND_SMTP_HOST_HIREEX` | `smtp.resend.com` | SMTP host |
| `RESEND_SMTP_PORT_HIREEX` | `587` | SMTP port (TLS) |
| `RESEND_SMTP_USER_HIREEX` | `resend` | SMTP user |
| `RESEND_SMTP_PASS_HIREEX` | *(обязат.)* | SMTP password (Resend API key) |
| `RESEND_SMTP_FROM_HIREEX` | *(пусто)* | Verified sender для GoTrue |
| `RESEND_API_KEY` | *(пусто)* | REST-ключ Resend; пусто — отправка выключена |
| `RESEND_FROM` | *(пусто)* | `From` транзакционных писем; пусто — отправка выключена |
| `HIREEX_RESEND__REPLY_TO` | *(пусто)* | Необязательный `Reply-To`; пусто — заголовка нет |
| `HIREEX_RESEND__SUPPORT_ADDRESS` | *(пусто)* | Адрес поддержки в футере; пусто — строки нет |
| `HIREEX_RESEND__UNSUBSCRIBE_ADDRESS` | *(пусто)* | `mailto:` для `List-Unsubscribe`; пусто — только HTTPS-ссылка |

**Важно**: GoTrue использует `RESEND_SMTP_PASS_HIREEX` для magic-link. При смене
ключа — редеплой и API, и GoTrue.

### Billing (необязательно)

По умолчанию billing выключен (`HIREEX_BILLING__PROVIDER=none`): процессор не создаётся, checkout / portal / top-up отвечают 404 «billing disabled», webhook-роуты отклоняют доставки. Цены планов по умолчанию 0 и задаются оператором в админке.

| Переменная | Default | Назначение |
|---|---|---|
| `HIREEX_BILLING__PROVIDER` | `none` | `none`, `lemonsqueezy` или `manual` |
| `LEMONSQUEEZY_API_KEY` | *(пусто)* | REST API key |
| `LEMONSQUEEZY_WEBHOOK_SECRET` | *(пусто)* | Webhook signature secret |
| `LEMONSQUEEZY_STORE_ID` | *(пусто)* | Ваш store id; обязателен при провайдере `lemonsqueezy` |

### Scoring & ingestion

| Переменная | Default | Назначение |
|---|---|---|
| `HIREEX_SCORING__BATCH_SIZE` | `25` | Jobs per batch |
| `HIREEX_SCORING__CONCURRENT_REQUESTS` | `3` | Параллельных вызовов OR |
| `HIREEX_SCORING__PARALLEL_JOBS` | `25` | Параллельных upsert'ов |
| `HIREEX_SCORING__TIMEOUT` | `120` | Per-job timeout, сек |
| `HIREEX_SCORING__MIN_DESCRIPTION_LENGTH` | `50` | Минимум длины описания |
| `HIREEX_PREFILTER__ENABLED` | `true` | Включить префильтр |
| `HIREEX_PREFILTER__MODEL` | `inclusionai/ling-2.6-flash:free` | Pre-filter slug |
| `HIREEX_PREFILTER__TIMEOUT` | `30` | Pre-filter timeout, сек |
| `HIREEX_HTTP__CONTACT` | *(пусто)* | Контакт (URL или email) в исходящем User-Agent: `HireEx/<version> (+<contact>)`; пусто — только `HireEx/<version>` |

### Auto-pipeline

| Переменная | Default | Назначение |
|---|---|---|
| `HIREEX_AUTO_PIPELINE` | `true` | Фоновый цикл ingest → score |
| `HIREEX_AUTO_INGEST_INTERVAL` | `1800` | Сек между ingest (30 мин) |
| `HIREEX_AUTO_SCORE_INTERVAL` | `300` | Сек между score (5 мин) |

### Agent tools

| Переменная | Default | Назначение |
|---|---|---|
| `TAVILY_API_KEY` | *(опц.)* | Tavily web-search (A-13). Требует `[agent.tools].tavily_enabled=true` |

### Logging

| Переменная | Default | Назначение |
|---|---|---|
| `LOG_LEVEL` | `INFO` | Python root logger |

---

## Per-user (user_settings)

Заменяет старый `.hireex/config.json` из ноутбучной эры. Каждое значение скоупом
на `users.id` (UUID), фильтрация на уровне БД.

**Дефолты**: `core/settings_store.py:_DEFAULTS` (строки 32-61).

| Поле | Тип | Default | Где доступно |
|---|---|---|---|
| `archetype` | string \| null | null | /settings |
| `skipped_onboarding` | bool | false | внутр. (после онбординга) |
| `backend` | string | `"openrouter"` | /settings |
| `model_default` | string | `"inclusionai/ling-2.6-flash:free"` | /settings |
| `model_fallback` | string | `"openai/gpt-oss-120b:free"` | /settings |
| `base_url` | string | `"https://openrouter.ai/api/v1"` | /settings (BYOK) |
| `prefilter_model` | string \| null | null | /settings |
| `source_enabled` | dict | *см. ниже* | /settings → Sources |
| `dedup_cosine_threshold` | float \| null | null | /settings |
| `dedup_similar_threshold` | float \| null | null | /settings |
| `openrouter_api_key` | string \| null | null | /settings (BYOK) |
| `tavily_api_key` | string \| null | null | /settings |

**`source_enabled` default**:

```python
{
    "greenhouse": True, "lever": True, "ashby": True,
    "workable": False, "remoteok": True, "wwr": True,
}
```

**API**: `GET /settings` (merged с `_DEFAULTS`), `PUT /settings` (UPSERT в
`user_settings`).

**В коде**:

```python
from core.settings_store import load_user_settings
settings = load_user_settings(current_user.id)
```

---

## Runtime admin (app_settings)

Тогглы и фича-флаги, которые оператор меняет без редеплоя. UI ещё нет, но строки
вставляются прямо:

```sql
INSERT INTO app_settings (key, value, last_modified)
VALUES ('feature.batch_resumable_ingest', 'true', now());
```

Типичные флаги (см. `core/feature_flags.py`):

| Флаг | Тип | Назначение |
|---|---|---|
| `feature.batch_resumable_ingest` | bool | Resumable ingest (MT-12) |
| `feature.semantic_dedup_enabled` | bool | Pgvector semantic dedup (MT-581) |
| `maintenance.skip_retention_sweep` | bool | Отключить ночной retention (только аварийно) |

---

## Ротация секретов

Все секреты — в [operations/github-secrets.md](operations/github-secrets.md):
куда какой секрет идёт, частота ротации (60 д для API key, 90 д для JWT),
пошаговые процедуры.

После любой ротации — `scripts/setup_github_secrets.sh` + деплой.

---

## Открытые вопросы политики

1. **Account deletion** — нет `DELETE FROM users`. Нужно cascade
   (`user_settings`, `job_scores`, `agent_audit_entries`, `user_credentials`) +
   email подтверждения. MT-XYZ.
2. **Data export (GDPR)** — нет endpoint'а для скачивания.
3. **Retention за пределами job_scores** — `job_listings` не чистится никогда.
4. **Resume storage** — `user_profiles`, без шифрования at rest.
5. **Admin impersonation audit** — `admin_audit` ведёт лог (MT-196), но UI нет.
