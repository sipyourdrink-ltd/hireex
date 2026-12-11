---
meta:
  translated_from: docs/guides/prefilter-usage.md
  translated_at: 2026-04-25T00:00:00Z
---

# Руководство по использованию LLM-предфильтра

LLM-предфильтр автоматически определяет нерелевантные вакансии и направляет их в отдельную таблицу `filtered_jobs`, оставляя в основной таблице `job_listings` только подходящие.

## Быстрый старт

### 1. Поиск вакансий с предфильтрацией

```bash
# Включить предфильтрацию при сборе вакансий
python -m flows.ingest "Python Developer" "Remote" greenhouse 50 --prefilter --prefilter-threshold 0.45

# Использовать пользовательский порог (0.0 = отфильтровать всё, 1.0 = ничего не фильтровать)
python -m flows.ingest "Data Engineer" "San Francisco" lever 25 --prefilter --prefilter-threshold 0.6
```

**Что происходит:**
- Вакансии с оценкой релевантности ≥ порога → сохраняются в `job_listings`
- Вакансии с оценкой < порога → сохраняются в `filtered_jobs`
- Обоснование предфильтра сохраняется в поле `ai_model_reasoning`
- Сырые данные предфильтра сохраняются в `raw_payload["prefilter"]`

### 2. Автономная фильтрация существующих вакансий

```bash
# Просмотреть существующие вакансии и отфильтровать нерелевантные
python -m flows.prefilter sweep --threshold 0.45 --limit 500 --dry-run

# Реально переместить (убрать --dry-run)
python -m flows.prefilter sweep --threshold 0.45 --limit 500 --days-back 30

# Обрабатывать небольшими батчами
python -m flows.prefilter sweep --threshold 0.5 --batch-size 10 --limit 100
```

**Что происходит:**
- Загружает необработанные вакансии из таблицы `job_listings`
- Применяет LLM-предфильтр к каждой
- Вакансии ниже порога: перемещаются из `job_listings` → `filtered_jobs`
- Вакансии выше порога: обновляются с метаданными предфильтра, остаются в `job_listings`

## Конфигурация

### Включить по умолчанию (config/settings.toml)
```toml
[prefilter]
enabled = true
threshold = 0.45
timeout = 90
concurrent = 4
```

### Опциональный стоп-лист (выключен по умолчанию)
```toml
[prefilter]
use_stoplist = true
stoplist_path = "config/job_filter.toml"
```

## Таблицы базы данных

- **`job_listings`**: Релевантные вакансии (оценка ≥ порога)
- **`filtered_jobs`**: Нерелевантные вакансии (оценка < порога)
- Обе таблицы имеют одинаковую схему
- Определение дубликатов работает в обеих таблицах

## Примеры

```bash
# Высокоточная фильтрация (меньше ложных срабатываний)
python -m flows.ingest "AI Engineer" "Remote" greenhouse 50 --prefilter --prefilter-threshold 0.7

# Широкая фильтрация (более агрессивная)
python -m flows.ingest "Software Engineer" "NYC" lever 50 --prefilter --prefilter-threshold 0.3

# Тестовый запуск — посмотреть, что было бы отфильтровано
python -m flows.prefilter sweep --dry-run --limit 50

# Очистить вакансии прошлой недели
python -m flows.prefilter sweep --days-back 7 --threshold 0.5
```

## Мониторинг

Проверить результаты предфильтрации:
```sql
-- Счётчик вакансий по таблицам
SELECT 'relevant' as type, COUNT(*) FROM job_listings
UNION ALL
SELECT 'filtered' as type, COUNT(*) FROM filtered_jobs;

-- Просмотреть обоснование предфильтра
SELECT role_title, ai_model_reasoning 
FROM job_listings 
WHERE ai_model_reasoning LIKE '%[prefilter]%';
```
