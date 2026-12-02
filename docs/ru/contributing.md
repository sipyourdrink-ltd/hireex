---
meta:
  translated_from: docs/contributing.md
  translated_at: 2026-04-25T00:00:00Z
---

# Участие в разработке

## Локальный цикл разработки

### API (Python / FastAPI)

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'

# запустить сервисы данных
docker compose up -d db redis

alembic upgrade head
uvicorn api.app:app --reload
```

### Web (Next.js)

```bash
cd web
npm install
npm run dev
```

Полный стек через Docker: `make all` или `docker compose up --build`.

## Стиль кода

- Python: **ruff** (`ruff check .`, `ruff format .`) + **mypy** (`mypy core api flows`). Длина строки — 88 символов. Google-style docstrings для публичных функций. Pydantic v2 на каждой границе ввода/вывода.
- TypeScript: **eslint** + **prettier**. Tailwind 4, utility-first; компоненты должны быть «тупыми», логика — в хуках.
- Коммит-сообщения: в духе conventional commits — `feat(scope): ...`, `fix(scope): ...`, `chore(scope): ...`. Тема ≤ 72 символа.

## Тесты

```bash
pytest                           # все тесты
pytest tests/unit/               # только unit
pytest tests/integration/ -m integ   # интеграционные (используют testcontainers)
pytest --cov=core --cov=api --cov=flows
```

Интеграционные тесты поднимают настоящий Postgres через `testcontainers`. Они медленнее; CI запускает их при открытии PR.

## Миграции

```bash
alembic revision --autogenerate -m "краткое описание"
alembic upgrade head
alembic downgrade -1   # откатить последнюю миграцию локально
```

Миграции находятся в `core/db/migrations/versions/`. Убедитесь, что `down-revision` чистый — мы стараемся сохранять миграции обратимыми.

## Evals (оценочные тесты)

Изменения в оценке должны быть проверены на тестовой выборке:

```bash
pytest tests/eval -m eval    # регрессионный eval vs. размеченные данные
```

Размеченные образцы хранятся в `tests/data/`. Если вы изменили промпт оценки так, что оценки сдвинулись, пересоберите золотую выборку.

## Документация

```bash
pip install -e '.[docs]'
mkdocs serve    # http://localhost:8000
```

Документация автоматически деплоится на GitHub Pages при пуше в `master` через `.github/workflows/docs.yml`. Конфиг: `mkdocs.yml` в корне репозитория; исходники — в `docs/`.

## Куда что класть

- **Новый LLM-адаптер** → `core/llm/backends/`.
- **Новый источник данных** → `core/sources/<name>/`.
- **API-маршрут** → `api/routes/`, зарегистрировать в `api/app.py`.
- **UI-компонент** → `web/src/components/` (общий) или `web/src/app/(main)/<route>/_components/` (привязанный к маршруту).
- **Дизайн-спецификация** → `dev/specs/` (только локально, в `.gitignore`).
- **Тикет** → `dev/tickets/open/` → перемещается в `dev/tickets/closed/` при мерже (только локально, в `.gitignore`).

## Перед открытием PR

- `ruff check .` проходит.
- `mypy` чистый (или обоснован `# type: ignore`).
- `pytest -m 'not eval and not integ'` зелёный.
- Миграции применены и обратимы.
- Если меняли промпт оценки или схему профиля — перезапустите eval и укажите дельту в описании PR.
