---
meta:
  translated_from: docs/tavily.md
  translated_at: 2026-04-25T00:00:00Z
---

# Интеграция Tavily

Tavily — опциональный инструмент веб-поиска в HireEx. Агент использует его как запасной вариант, когда детерминированные пути извлечения данных не срабатывают, а с T-507 — ещё в двух местах, защищённых флагами функций. Этот документ охватывает:

1. Что Tavily делает для агента.
2. Когда и почему вызывается Tavily.
3. Как включить два новых места вызова.
4. Ожидаемые расходы в день при настройках по умолчанию.

## Что делает Tavily

Адаптер (`core/agents/adapters/tavily.py`) предоставляет четыре эндпоинта Tavily через один класс:

* **`/search`** — запрос → ранжированные результаты. Канал `web` по умолчанию для `fire_query`.
* **`/extract`** — URL → markdown + raw_content. Используется в каскаде извлечения (Path D) и `fire_query` для обогащения веб-результатов реальным markdown страницы вместо фрагмента из 200 символов.
* **`/crawl`** — URL → рекурсивный обход (с ограничением глубины). Используется Path C, когда все встроенные маршруты не находят нужное, но у компании есть канонический URL careers.
* **`/map`** — URL → плоский список URL-адресов в стиле sitemap. Дешевле `/crawl`, когда карты сайта достаточно.

Каждый эндпоинт возвращает `[]` / `None` при любой ошибке (4xx/5xx, таймаут, превышение лимита, отсутствие ключа). Вызывающий код деградирует молча — Tavily никогда не является обязательным.

## Когда Tavily срабатывает

Места вызова в порядке приоритета (сверху вниз = дешевле):

| Место | Флаг | По умолчанию | Заметки |
|---|---|---|---|
| Extraction Path C (`/crawl`) | `tools.tavily_enabled` + ключ | ВКЛ при наличии ключа | Срабатывает только когда все встроенные маршруты (`/jobs`, `/careers`, …) не находят нужное. |
| Extraction Path D (`/extract`) | `tools.tavily_enabled` + ключ | ВКЛ при наличии ключа | Предобрабатывает careers-страницу для LLM-зонда. |
| `fire_query` веб-канал (`/search` + `/extract`) | `tools.tavily_enabled` + ключ | ВКЛ при наличии ключа | Только когда `channel` задачи — `google` / `duckduckgo` / `web`. |
| Boot-decomposition fresh-news зонд (`/search`) | `AGENT_TAVILY_BOOT_DECOMP` | **ВЫКЛ** | Один вызов на незнакомую seed-компанию (без строки зонда в последние 14 д). |
| `fire_query` augmentation (`/search`) | `AGENT_TAVILY_FIRE_QUERY_AUGMENT` | **ВЫКЛ** | Один вызов на seed-запрос с историческим `yield_count < 2`. |

Каждое место вызова создаёт строку `audit.write("tavily.called" | "tavily.skipped", {reason})`.
Причина пропуска — одна из:

* `no_key` — ключ Tavily не найден (ни в env, ни в `user_settings.json`).
* `cost_cap` — зарезервировано для будущего ограничения по стоимости.
* `budget_exhausted` — достигнут лимит на тик.
* `cache_hit` — строка зонда уже есть для этой компании в окне 14 д.
* `feature_flag_off` — флаг этого места вызова выключен.
* `rate_limit` — 429 от Tavily или локальный токен-бакет отказал.

Для построения дерева решений по логам: `grep agent_audit_entries` по `event IN ('tavily.called', 'tavily.skipped')`.

## Как включить новые места вызова

Оба выключены по умолчанию, пока нет телеметрии стоимости на вызов. Задайте переменные окружения (например, в `.env`):

```sh
AGENT_TAVILY_BOOT_DECOMP=true
AGENT_TAVILY_FIRE_QUERY_AUGMENT=true
AGENT_TAVILY_TICK_CALL_CAP=20
```

Лимит на тик (`AGENT_TAVILY_TICK_CALL_CAP`) — жёсткий потолок, реализованный в `TickTavilyBudget` в `core/agents/tavily_gate.py`; бюджеты планировщика (wall / tokens / HTTP) остаются главными — лимит на тик является узким вторым затвором, специфичным для стоимости Tavily.

Перезапустите API-контейнер, чтобы переменные окружения применились:

```sh
docker compose restart api
```

При запуске координатор выведет ровно одно событие `tavily.ready {source, key_hint}` или `tavily.unavailable {reason}` — для подтверждения, откуда взялся ключ.

## Ожидаемые расходы при настройках по умолчанию

При обоих флагах **выключенных** (по умолчанию):

* Path C / Path D срабатывают только когда детерминированное извлечение не справляется (~10–20% компаний в среднем).
* `fire_query` веб-канал срабатывает только когда `channel` задачи — `google` / `duckduckgo` / `web` — зависит от состава seed-запросов оператора.
* Boot decomposition и seed-query augmentation молчат.

Типичное количество вызовов в день (режим candidate-mode hunt, 1 сессия / день, ~200 задач):

| Место | Вызовов / день | Стоимость единицы | Стоимость / день |
|---|---|---|---|
| Path C | 20–40 | $0.005 | $0.10–$0.20 |
| Path D | 10–20 | $0.005 | $0.05–$0.10 |
| `fire_query` web | 0–20 | $0.005 | $0.00–$0.10 |
| **Итого** | **30–80** | | **$0.15–$0.40** |

При **обоих новых флагах включённых**:

| Место | Вызовов / день | Стоимость единицы | Стоимость / день |
|---|---|---|---|
| Boot fresh-news | 20–50 (по одному на новую компанию) | $0.005 | $0.10–$0.25 |
| Fire-query augment | до `AGENT_TAVILY_TICK_CALL_CAP × ticks` | $0.005 | $0.10–$2.00 |
| **Итого (включая дефолты)** | **50–150+** | | **$0.25–$2.40** |

Реальные цены зависят от тарифа Tavily. Обновите `TAVILY_COST_PER_CALL_USD` в `web/src/components/agent/ToolStatusBlock.tsx`, если ваш тариф отличается — UI считает стоимость на стороне клиента только по числу вызовов.

## Телеметрия

Живая телеметрия доступна на `/agent` (вкладка Overview) в блоке «Tools status». Бэкенд отдаёт метрики из Redis hash:

```
GET /agent/tools/tavily/metrics
→ {
    name: "tavily",
    status: "ready" | "not_configured",
    source: "env" | "settings" | "pydantic" | null,
    flags: { tavily_enabled, boot_decomp, fire_query_augment, tick_call_cap },
    metrics: { calls, errors, tokens_out, latency_ms_p50, last_called_at }
  }
```

Ключ хеша: `hireex:tool:tavily.search:metrics`; запись происходит через декоратор `@instrument("tavily.search")` на `TavilyWebSearch.search`. Повторяет паттерн T-505 для `hireex:proc:*:metrics`.

## Откат / аварийный выключатель

Инструмент всегда можно безопасно отключить:

* Уберите `TAVILY_API_KEY` из `.env` и `user_settings` — каждое место вызова выдаст `tavily.skipped {reason: "no_key"}` и вернётся к ветке без Tavily.
* Задайте `AGENT_TAVILY_BOOT_DECOMP=false` / `AGENT_TAVILY_FIRE_QUERY_AUGMENT=false`, чтобы выключить только новые места вызова, не затрагивая Path C / Path D.
* Задайте `AGENT_TAVILY_TICK_CALL_CAP=0`, чтобы отклонять все вызовы Tavily на уровне бюджета тика, сохранив при этом возможность инициализации адаптера (полезно для постепенного отката).

Порядок откатов каскада извлечения A → B → C(Tavily) → D не изменился в T-507 — новые места вызова являются аддитивными.
