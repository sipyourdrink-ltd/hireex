# Скоринг

Этот документ описывает, как строка `JobListing` превращается в per-user строку
`job_scores` — LLM-вызов, формирующий fit-скор (на собственном ключе модели
пользователя), и donor-reuse short-circuit, позволяющий пропустить вызов, если
эмбеддинг-похожий пир уже оценён.

## Высокоуровневый пайплайн

```
JobListing (после префильтра)
        │
        ▼
   per-user gate ── уже оценено? ─► skip
        │
        ▼
   donor lookup ── nearest neighbour найден? ─► копировать скор, audit reuse
        │
        ▼ (нет донора)
   LLM scorer на ключе пользователя ── нет ключа? ─► 400 llm_key_missing
        │                              (prompts/score_job.md)
        ▼
   persist в job_scores (+ model_used, счётчики токенов)
```

Точка входа оркестратора — `flows.score.run_scoring_for_user()`; цикл по
unscored job'ам и вызов `core.scoring.per_user.score_and_persist()` per row.

## Per-user uniqueness

`job_scores` — ключ `(user_id, job_listing_id)` — каждый юзер получает свою
строку даже когда underlying `JobListing` шарится. Здесь surface'ится
multi-tenant модель HireEx: ингест общий, скоринг — per-user.

`core/scoring/per_user.py` несёт хелпер выборки — возвращает кортежи
`(user_id, job_listing_id)` где есть `JobListing` но нет `job_scores`, с
plan-aware capping (`runs_per_day`, `ranked_jobs_per_day`).

## In-flight claim

Чтобы две реплики не скорили одну `(user, job)` пару, путь выборки берёт
короткий `is_in_flight` claim на строке `job_scores`. Крон `score_lock_sweep`
(`core/maintenance/score_locks.py`, каждые 5 мин) освобождает claim'ы старше
15 мин — упавший воркер не парковает строку навсегда.

## Donor reuse (Pro short-circuit)

`core/scoring/reuse.py` имплементит donor lookup. У каждого юзера эмбеддинг
профиля в `pgvector`. Когда Pro попадает на unscored job, lookup делает
cosine-similarity NN-запрос против юзеров, у кого `job_scores` строка для
того же `JobListing` уже есть. Выше threshold существующий скор копируется в
новую строку для запросившего юзера, с `score_reused_from = donor_user_id` и
`reuse_similarity = cosine_value`.

Plus получают тот же lookup, но в shadow-режиме: LLM всё равно зовётся, donor-
скор записывается для delta-аудита (`score_reuse_audit`), live-скор побеждает.
Это путь сбора данных для тюнинга threshold.

Free пропускают donor reuse целиком.

## Ключ модели

Скоринг идёт на ключе OpenRouter, который пользователь сохранил в настройках;
ключ оператора для вызовов пользователя не используется. `score_jobs`
останавливается с залогированным `llm_key_missing`, если ключа нет, а роуты
`/score/run`, `/score/rescore-one` и `/rescore` отвечают 400 до постановки
работы в очередь. См. `docs/billing.md`. Ничего не оценивается и не списывается
за вызов; строка скора хранит `model_used`, `prompt_tokens` и
`completion_tokens` для справки.

## LLM-промпт

`prompts/score_job.md` инструктирует LLM выдавать структурированный JSON по
осям:

- `match` — fit между профилем и ролью
- `penalty` — явные deal-breaker'ы (локация, комп, missed must-have)
- `risk` — мягкие сигналы (стадия компании, team-fit cues)
- `friction` — application-логистика (visa, time-zone, equity)
- `unified` — скор, попадающий в tier-ring UI
- `reasoning` — короткое обоснование в job-detail
- `tailoring_hint` — одно предложение совета для отклика

Модуль `core.scoring.formulas` считает `unified` из четырёх осей,
`core.scoring.sanitisation` клампит плохой LLM-вывод (out-of-range, NaN) до
безопасных дефолтов, чтобы malformed-вызов не отравил UI.

## Salvage layer

LLM JSON-вывод чинится (MT-940) через `core.llm.json_repair` до парсинга, так
что одна trailing comma или unquoted key не тратит платный вызов. Попытки
ремонта логируются с original payload truncated до 4 KiB.

## Caps и plan gates

Дневные cap'ы форсятся в двух местах:

- `runs_per_day` — capacity для per-user batch run'а; чекается на оркестраторе.
- `ranked_jobs_per_day` — слайс scored-строк, показываемый в дневном брифинге.
  Free 3, Plus 30, Pro unlimited (`None`).

Выбор модели планом не ограничивается: вызов идёт на ключе пользователя.

## Observability

Каждый scoring-вызов пишет:

- `job_scores` — per-user скор-строка с `model_used`, `prompt_tokens`,
  `completion_tokens` и `score_reused_from` / `reuse_similarity` при donor
  short-circuit.

KPI-дашборд читает `job_scores` для per-user метрик.
