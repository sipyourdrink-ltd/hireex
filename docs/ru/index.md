# HireEx — Multi-Tenant SaaS для ранжирования вакансий

HireEx — это multi-tenant SaaS-платформа, которая ранжирует вакансии под профиль
кандидата с помощью LLM. Оператор и его пользователи Free/Plus/Pro загружают
вакансии из четырёх источников, прогоняют через LLM-префильтр и скоринг, и
получают дневной брифинг с ранжированными возможностями и обоснованием по каждой.

## Что такое HireEx сегодня

- **Multi-tenant**: одна Postgres, эмбеддинги профилей per-user, скоринг-записи
  per-(user, job).
- **SaaS-бэкенд** (`api/`): FastAPI на Uvicorn, JWT-аутентификация через GoTrue
  (свой контейнер), необязательный подписочный биллинг (Lemon Squeezy webhook
  → `users.plan`). Вызовы моделей идут на собственном ключе OpenRouter
  пользователя; ничего не перепродаётся.
- **Веб-фронт** (`web/`): Next.js 16 App Router, TanStack Query + Table 8,
  dark-mode-first.
- **Ингест**: адаптеры официальных API (ATS Direct для Greenhouse / Lever /
  Ashby / Workable, JSON Remote OK, RSS We Work Remotely) опрашивают источники
  и кладут нормализованные `JobListing` в Postgres.
- **LLM-пайплайн**: ингест → префильтр (LLM-отсев) → скоринг (per-user fit,
  на ключе пользователя) → дашборд.
- **Переиспользование скоринга**: Pro могут копировать скоры от похожих доноров
  (nearest-neighbour по эмбеддингу профиля), Plus тестируют это в shadow-режиме.

## Высокоуровневая петля

| Фаза | Вход | Выход | Файл |
|------|------|-------|------|
| **Ингест** | Запросы к источникам | Нормализованные `job_listings` | `flows/ingest.py` |
| **Префильтр** | Неоценённые вакансии | LLM pass/fail в `filtered_jobs` | `flows/prefilter.py` |
| **Скоринг** | Вакансия + профиль | Per-user `job_scores` + токены | `flows/score.py`, `core/scoring/per_user.py` |
| **Показ** | Оценённые вакансии | UI-триаж (sort, archive, apply) | `web/`, `api/routes/jobs.py` |

## Архитектура в общих чертах

```
┌────────────────────────────────────┐
│ Ингест (официальные API)           │
│ ats_direct + remote_rss            │
└──────────────┬─────────────────────┘
               │ нормализованные строки
               v
        ┌──────────────┐
        │ Префильтр    │ дешёвая LLM
        └──────────────┘
               │
               v
        ┌──────────────┐
        │ Скоринг      │ сильная LLM, ключ юзера
        └──────────────┘
               │
      ┌────────┴────────┐
      v                 v
   FastAPI           Next.js 16
   (api/)            (web/)
      │                 │
      └────────┬────────┘
               v
          Postgres + Redis + pgvector
```

## Ключевые компоненты

- **Адаптеры ингеста** (`core/sources/{ats_direct,remote_rss}/`):
  клиенты публичных API ATS-бордов и опубликованных remote-фидов; без
  логинов в аккаунты и без браузерной автоматизации. Поток ингеста
  раскидывается через
  `core.sources.registry.get_enabled_adapters(user_id)`, чтобы уважать
  per-user-тогглы.
- **LLM-префильтр** (`flows/prefilter.py`, `core/filters/llm_prefilter.py`):
  быстрый pass/fail по title + description. Дешёвая модель, очевидные
  несовпадения — в таблицу `filtered_jobs`.
- **Скоринговый движок** (`flows/score.py`, `core/scoring/engine.py`): per-user
  LLM-вызов на промпте `prompts/score_job.md`. Выдаёт структурированный JSON
  (axes: match, penalty, risk, friction, unified; reasoning; tailoring hint).
  Сохраняется через `core.scoring.per_user.score_and_persist` (donor reuse +
  токены); вызов идёт на собственном ключе пользователя.
- **Биллинг** (`core/billing/plans.py`, `core/billing/lemonsqueezy.py`):
  необязательные подписочные планы; без кошелька и платы за вызов. См.
  [Биллинг](billing.md).
- **Переиспользование скоринга** (`core/scoring/reuse.py`,
  `core/scoring/per_user.py`): Pro получают short-circuit (NN-поиск по
  эмбеддингу). Plus тестируют в shadow-режиме (LLM всё равно вызывается,
  дельта в `score_reuse_audit`).
- **Поверхность агента** (`core/agents/`): асинхронный координатор, каналы
  сигналов, диспатч задач. Оркестрирует HTML-извлечение, проверки
  релевантности, приоритизированный планировщик.
- **API** (`api/`): FastAPI с роутами для `/jobs`, `/settings`,
  `/score`, `/rescore`, админ-поверхностей. CORS allow-list по
  `settings.web.public_origin`.
- **Веб** (`web/src/app/`): Next.js layout, страница триажа (`/jobs`),
  деталь вакансии (`/score/[id]`), настройки.

## Пользователи и планы

| Роль | Free | Plus | Pro |
|------|------|------|-----|
| **Скоринг-вызовы** | 20/день | 100/день | без лимита |
| **Переиспользование скоринга** | — | shadow-режим | живой short-circuit |
| **Доступ к моделям** | claude-opus-4-mini | claude-opus-4 | + другие |
| **Фича агента** | ограниченная | стандартная | полная |

**Оператор** (вы) бутстрапит тенант и настраивает источники ингеста и биллинг.

## Деплой

- **Контейнеры**: FastAPI (`api/`), Next.js (`web/`), Postgres, Redis. Опционально
  Caddy reverse-proxy (`deploy/vps/Caddyfile.fragment`).
- **Auth**: GoTrue в контейнере + JWT bearer на каждый эндпоинт (кроме
  `/healthz`, `/auth/*`).
- **Админ-пайплайн**: `api/supervisor.py` авто-цикл ингеста (30 мин) и скоринга
  (5 мин) для админ-пользователя. MT-231: replica-safe через
  `pg_try_advisory_lock()`.
- **Фоновые джобы**: RQ-агент-координатор + трекинг бюджета Tavily в Redis.

## Документация

- **[Руководство оператора](operator-guide.md)** — точка входа на простом языке.
- **[Начало работы](getting-started.md)** — установка, конфиг, бутстрап тенанта.
- **[Архитектура](architecture.md)** — полный референс компонентов и потока данных.
- **[Конфигурация](configuration.md)** — settings-схема, env-переменные, тогглы.
- **[Конфиденциальность и данные](privacy-and-data.md)** — что внутри тенанта,
  что уходит наружу.
