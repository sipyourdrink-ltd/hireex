# Начало работы

HireEx — это self-hosted multi-user веб-приложение. Гид покрывает и регистрацию
конечного пользователя на развёртывании, и подъём свежего dev-окружения.

---

## Конечному пользователю: регистрация на вашем развёртывании

1. **Откройте URL вашего развёртывания** (например, `https://app.example.com`) и нажмите «Sign up».
2. **Введите email** и нажмите magic-link. В почте — ссылка от GoTrue (отправлена
   через Resend).
3. **Кликните ссылку**, чтобы подтвердить email и создать аккаунт. По умолчанию
   тариф Free.
4. **Настройте профиль:**
   - Откройте `/settings` на вашем развёртывании.
   - Добавьте OpenRouter API key (бесплатный тариф на
     [openrouter.ai](https://openrouter.ai)) или BYOK.
   - Выставьте archetype, источники вакансий, предпочтения скоринга.
5. **Загрузите резюме** на дашборде и стартуйте пайплайн.
6. **Апгрейд до Plus или Pro** в любой момент через Lemon Squeezy.

---

## Разработчику: локальная установка

### Требования

- **Docker** + **Docker Compose** (v2+).
- **uv** (Python package manager). [astral.sh/uv](https://astral.sh/uv).
- **Node.js** v18+ для веб-фронта.
- **Python 3.11+** для API и воркеров.

### Быстрый старт

```bash
git clone <repo> rebirth && cd rebirth
./scripts/quickstart.sh
```

После ~30 секунд стэк живой:

- **Веб-дашборд:** http://localhost:3000
- **API docs:** http://localhost:8000/docs
- **Health check:** `curl http://localhost:8000/health`

Дальше:

1. Откройте http://localhost:3000/settings.
2. Вставьте ключ OpenRouter (или BYOK).
3. Нажмите «Start pipeline» на дашборде.

### Ручная установка

#### 1. Окружение

```bash
cp .env.example .env
# Отредактируйте .env:
#   OPENROUTER_API_KEY
#   HIREEX_AUTH__JWT_SECRET (генерируйте: openssl rand -base64 64)
#   URL Postgres и Redis (compose поднимет на дефолтных)
#   Resend SMTP creds (для транзакционной почты)
#   GoTrue JWT secret (должен совпадать с API)
```

#### 2. БД и Redis

```bash
docker compose up -d db redis
docker compose ps  # оба должны быть "healthy"
```

#### 3. API

```bash
uv sync
alembic upgrade head
python -m uvicorn api.main:app --host 0.0.0.0 --port 8000 --reload
```

#### 4. Worker (опционально)

```bash
python -m prefect.cli prefect server start
python -c "from flows.score import score_batch; score_batch(batch_size=25)"
```

#### 5. Веб-фронт

```bash
cd web && npm install && npm run dev
```

### Прод-подобный деплой

```bash
docker compose up -d
sleep 10
curl http://localhost:8000/health
```

### Типовые задачи

**Логи:**

```bash
python scripts/manage.py -a logs --service api --lines 100
docker compose logs -f api  # локально
```

**SQL-запросы:**

```bash
python scripts/manage.py -a db-query --sql "SELECT count(*) FROM users"
```

**Перезапуск:**

```bash
docker compose restart api
docker compose down && docker compose up -d  # полный сброс
```

**psql shell (локально):**

```bash
docker compose exec db psql -U hireex -d hireex
```

**Снести данные:**

```bash
docker compose down -v
```

---

## Справка по конфигу

Смотрите [configuration.md](configuration.md) — все `HIREEX_*` env-переменные,
per-user `user_settings`, админский `app_settings`, фича-флаги.

## Траблшутинг

**«API не отвечает»**

1. `docker compose ps` — Postgres и Redis healthy?
2. `docker compose logs api | grep -i database`.
3. Свежий старт: `docker compose exec api alembic upgrade head`.

**«Magic link не приходит»**

1. `RESEND_SMTP_PASS_HIREEX` должен совпадать с ключом аккаунта.
2. `docker compose logs auth`.
3. Sender: `RESEND_SMTP_FROM_HIREEX` — адрес на домене, подтверждённом в вашем аккаунте Resend (например, `no-reply@example.com`).

**«Скоринг падает с LLM-ошибкой»**

1. Ключ OpenRouter валиден?
   [openrouter.ai/keys](https://openrouter.ai/keys).
2. Rate-limit: `curl -H "Authorization: Bearer <key>"
   https://openrouter.ai/api/v1/models`.
3. Логи: `docker compose logs api | grep -i "openrouter\|scoring"`.

## Дальше

- [configuration.md](configuration.md) — env-переменные и settings.
- [privacy-and-data.md](privacy-and-data.md) — обработка и retention.
- [operations/github-secrets.md](operations/github-secrets.md) — ротация секретов.
