---
meta:
  translated_from: docs/guides/local-db.md
  translated_at: 2026-04-25T00:00:00Z
---

Локальный Supabase Postgres: настройка, резервное копирование, восстановление, переключение

Обзор
- Запускайте локальный Supabase Postgres через Docker Compose на 127.0.0.1:54322.
- Безопасно делайте резервные копии облачной базы и восстанавливайте локально.
- Переключайте приложение между облаком и локальной базой, изменив одну переменную `.env`.

Требования
- Docker + Docker Compose установлены.
- psql доступен локально (`psql --version`).
- DSN облачной базы (pooler DSN). Не коммитьте секреты.

1) Запуск локального Supabase
- Вариант A (рекомендуется, вместе с Redis): `docker compose up -d db`
- Вариант B (отдельный файл): `docker compose -f supabase/docker-compose.local.yml up -d`
- Проверить контейнер: `docker ps`
- Проверить базу: `PGPASSWORD=postgres psql -h 127.0.0.1 -p 54322 -U postgres -d postgres -c "SELECT 1;"`

2) Резервная копия облачной базы
- Убедитесь, что `.env` содержит `HIREEX_DATABASE__URL`, указывающий на pooler DSN облака (postgresql+asyncpg://... или postgresql://...).
- Запустите одно из:
  - `./scripts/local_db_ops.py backup` (Python-обёртка; нормализует драйвер)
  - `./run.sh backup` (shell-обёртка)
- Результат: `backups/backup_YYYYmmdd_HHMMSS.sql` (исключён из VCS).

3) Восстановление в локальную базу
- Запустите локальную базу, если ещё не запущена (см. шаг 1).
- Запустите одно из:
  - `./scripts/local_db_ops.py restore` (использует последний бэкап)
  - `scripts/db_restore_local.sh` (bash-версия)
- Процесс восстановления:
  - Находит последний файл `backups/backup_*.sql`.
  - Ждёт, пока локальная база станет здоровой.
  - Удаляет и пересоздаёт схему `public`.
  - Применяет резервную копию.
  - Выводит таблицы и тестовый счётчик `job_listings`, если таблица существует.

4) Переключение окружений
- Локальный DSN: `HIREEX_DATABASE__URL=postgresql+asyncpg://postgres:postgres@127.0.0.1:54322/postgres`
- Используйте одно из:
  - `./scripts/local_db_ops.py switch-local` (записывает локальный DSN в .env, сохраняет .env.cloud при отсутствии)
  - `scripts/use-env.sh local|cloud` (переключение через симлинки)
- Приложение уже читает `HIREEX_DATABASE__URL`; менять код не нужно.

5) Проверка приложения с локальной базой
- Подключение: `python3 __main__.py check-db -t 10`
- Тестовые данные: `python3 __main__.py list-jobs --limit 10`
- Опционально: `python3 __main__.py db-manage stats`, `./run.sh update --check-all --min-score 70`
- Быстрый дым-тест: `./scripts/local_db_ops.py smoke` (таймауты 30с там, где возможно)

Обслуживание
- Остановить и удалить локальную базу (с удалением тома):
  - `docker compose -f supabase/docker-compose.local.yml down -v`
- Устранение неполадок:
  - Конфликт портов: убедитесь, что `54322` свободен (`lsof -i :54322`).
  - Healthcheck не проходит: проверьте логи контейнера (`docker logs hireex_supabase_db`).
  - Повреждённый том: `down -v` для удаления и пересоздания.
  - Проблемы с DNS/Pooler: `core/db/engine.py` выводит полезные подсказки и проверяет локальный `127.0.0.1:54322`.

Заметки
- Бэкапы исключены через `.gitignore` (`backups/*`). Не коммитьте секреты.
- Рассмотрите хранение бэкапов за пределами репозитория и/или шифрование в покое.
