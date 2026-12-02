# Конфиденциальность и данные

HireEx — это self-hosted multi-user веб-приложение. Пользовательские данные
живут в Postgres и object storage оператора. Здесь — что хранится, где, сколько и
как защищается.

---

## Хранение

### Managed Postgres (multi-tenant)

Хостится на Supabase (или эквиваленте). Каждая таблица фильтруется по `user_id`;
RLS-политики гарантируют изоляцию на уровне БД.

| Таблица | Что хранит | Владелец |
|---|---|---|
| `users` | Идентичность (email, auth-token, plan, created_at) | User |
| `user_settings` | Предпочтения, ключи, креды | User |
| `user_profiles` | Распарсенное резюме (текст, скиллы, опыт) | User |
| `job_listings` | Сграбленные вакансии | Глобально (общая, дедуп) |
| `job_scores` | Per-user скоринг | User |
| `agent_audit_entries` | Аудит агента (boot, task) | User (MT-13 long-memory) |
| `admin_audit` | Имперсонация и админ-действия | Глобально (только админ) |
| `model_calls` | Метаданные LLM-вызовов | User (биллинг) |

### Object storage

(Сейчас неясно, хранятся ли PDF резюме; см. action items ниже.)

Предполагается S3 или эквивалент, ключи по `user_id`.

### Email

- **GoTrue (auth-контейнер)**: magic-link токены, email verification state. TTL
  24 часа.
- **Resend (аккаунт и домен оператора)**: метаданные транзакционной почты
  (delivery, bounce, sent_at). Retention настраивается в дашборде Resend.

### Redis (эфемерное)

- **DB 0**: кэш (sessions, dedup, rate-limit). TTL-эвикция.
- **DB 3**: RQ-очередь (scored jobs, ingest batches). До завершения или
  dead-letter.

---

## Retention и удаление

### Per-plan (job_scores)

Очищается ночным `core/maintenance/retention.py` по плану:

| План | job_scores | Agent audit (long-memory) |
|---|---|---|
| Free | 7 дней | 365 д (только boot_complete, task_completed) |
| Plus | 30 дней | 365 д (только long-memory события) |
| Pro  | 180 дней | 365 д (полный аудит + long-memory) |

**Аудит-таблицы (вне per-user, на всех планах)**:

- `score_reuse_audit` — 30 дней
- `webhook_inbox` — 14 дней (LS webhooks)
- `model_calls` — 365 дней (cost reconciliation)
- `maintenance_runs` — 90 дней при ok=true, 365 при ok=false
- `admin_audit` — 730 дней (2 года) дефолтно; тюнинг через
  `HIREEX_OBSERVABILITY__ADMIN_AUDIT_RETENTION_DAYS` (MT-196)

**Agent dead-letter**: 90 дней (RQ-внутренний failed-registry — 7 дней).

**Корпус (НИКОГДА не очищается)**: `job_listings`, `agent_signals`,
`agent_job_postings`, `agent_signal_channels`.

### Удаление аккаунта

Сейчас endpoint'а нет (action item). При реализации cascade удалит:
`user_settings`, `user_profiles`, `job_scores`, `agent_audit_entries`, строки в
`admin_audit`, `user_credentials`, резюме в object storage.

### Распарсенное резюме

`user_profiles` хранит текст без шифрования at rest (action item).

---

## Изоляция тенантов

Каждый SQL-запрос фильтруется по `user_id` на уровне приложения и опц. через RLS
на уровне БД.

- **RLS**: см. `core/db/rls.py` или GRANT'ы в миграциях.
- **Implicit filtering**: контекст `current_user` (из GoTrue JWT) пропихивается
  через все роуты; неаутентифицированные запросы реджектятся до доступа к
  данным.
- **Аудит**: имперсонация логируется в `admin_audit` (admin_id, user_id,
  action, timestamp).

---

## Outbound-данные

### LLM-провайдеры

При скоринге HireEx отправляет:

1. **Описание вакансии** (title, company, description, metadata).
2. **Агрегированный профиль** (archetype, target roles, skills, salary,
   constraints).

Уходит в OpenRouter (`https://openrouter.ai/api/v1`) → выбранная модель.
Применяется политика провайдера. См. openrouter.io/privacy.

**BYOK**: при пользовательском ключе вызов идёт напрямую к этому провайдеру с
теми же данными.

### Job-board API

- **ATS** — публичные API бордов Greenhouse, Lever, Ashby, Workable.
- **Remote-фиды** — публичный JSON API Remote OK и RSS We Work Remotely.

Используются только официальные эндпоинты без авторизации: креды сторонних
аккаунтов не хранятся и не передаются, браузерной автоматизации нет. Запросы
представляются как `HireEx/<version>`, плюс контакт оператора, если задан
`HIREEX_HTTP__CONTACT`.

### Email

- **GoTrue magic-link** — через Resend SMTP relay.
- **Транзакционные** — invoice, subscription updates, password resets.

### Третьи стороны

- **Lemon Squeezy** — webhook'и подписок на `/webhooks/billing` развёртывания (только при `HIREEX_BILLING__PROVIDER=lemonsqueezy`)
  (email, plan, subscription id в payload).
- **GitHub** — CI/CD-логи только для коллабораторов приватного репо.

---

## Безопасность

- **Auth**: GoTrue magic-link, без хранения паролей. Cookie `hireex-session` с
  JWT, подписан `HIREEX_AUTH__JWT_SECRET`. HTTPS-only в проде.
- **In transit**: HTTPS на API, TLS на Postgres/Redis.
- **At rest**: Postgres шифруется на стороне Supabase (default on); Redis
  зависит от провайдера; резюме в БД не шифруется на уровне поля (action item).
- **Rate-limit**: per-user через Redis-счётчики; per-IP middleware.
- **Аудит**: `admin_audit`, `model_calls`, `agent_audit_entries` (MT-14).
- **Секреты**: GitHub Secrets (prod) / `.env` (dev). Ротация — см.
  [operations/github-secrets.md](operations/github-secrets.md). JWT — каждые 90
  дней или при компрометации.

---

## Export и GDPR

- **Export** — endpoint'а нет (action item).
- **Right to deletion** — через support. Cascade: профиль, настройки, креды,
  job_scores и agent_audit (в окне retention), long-memory события (365 дней).
  Caveat: `job_listings` глобальный, не удаляется.
- **Backups**: PITR Supabase 7 дней; данные могут жить в бэкапах до 30 дней
  (SLA провайдера).

---

## Третьи стороны (sub-processors)

Supabase, Upstash/Aiven/Redis Enterprise, OpenRouter, Resend, Lemon Squeezy,
GitHub. Privacy policies каждого:

- supabase.com/privacy
- openrouter.io/privacy
- resend.com/privacy
- lemonsqueezy.com/privacy

---

## Чем управляет пользователь

В `/settings`: archetype, target roles, skills; источники (вкл/выкл); LLM
провайдер и модель (BYOK); API-ключи (Tavily, OpenRouter).
Хранятся в `user_settings`, всегда encrypted in transit (HTTPS).

---

## Action items

1. **Endpoint удаления** (`DELETE /account`) с cascade и confirmation email.
2. **Data export** (CSV/JSON) для GDPR.
3. **Шифрование резюме** на уровне поля.
4. **Резюме PDF**: где хранятся (BYTEA или S3) — нужен аудит.
5. **Retention page** на развёртывании.
6. **IP logging** — нужно ли хранить IP в `admin_audit` / `model_calls`?
7. **Webhook log retention** — оставить 14 дней или дольше?
8. **Long-memory scope** — `boot_complete` и `task_completed` 365 дней даже на
   Free (MT-13); может, per-plan?

**Чек-лист оператора**:

- [ ] Privacy policy на развёртывании (включая sub-processors).
- [ ] Retention policy опубликована.
- [ ] Refund policy, если billing включён.
- [ ] GDPR DPA доступна (если ожидаются EU юзеры).
- [ ] Резидентность (Израиль) подтверждена с Supabase + Upstash.
- [ ] Регулярные тесты восстановления бэкапов (минимум еженедельно).
