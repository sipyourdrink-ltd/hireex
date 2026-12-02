# Скоринг

Этот документ описывает, как строка `JobListing` превращается в per-user строку
`job_scores` — LLM-вызов, формирующий fit-скор, кошелёк-плумбинг, оплачивающий
его, и donor-reuse short-circuit, позволяющий Pro-пользователям пропустить
вызов, если эмбеддинг-похожий пир уже заплатил.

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
   wallet quote ── недостаточно средств? ─► reject
        │
        ▼
   LLM scorer ── prompts/score_job.md
        │
        ▼
   wallet consume + persist в job_scores
```

Точка входа оркестратора — `flows.score.run_scoring_for_user()`; цикл по
unscored job'ам и вызов
`core.scoring.with_quote.score_and_persist_with_wallet()` per row.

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

## Wallet path

`score_and_persist_with_wallet()` зовёт `core.billing.wallet.quote_call()` до
LLM, потом `consume_call()` после. Контракт кошелька — в
`docs/wallet-and-billing.md`. Коротко:

1. `quote_call` резервирует tentative `model_calls`, проверяет план, поднимает
   на нехватке средств / mismatch'е тарифа.
2. LLM зовётся.
3. На успехе `consume_call` финализирует строку, дебетит кошелёк, append в
   `wallet_ledger` SPEND — всё под `pg_advisory_xact_lock` и `FOR UPDATE` на
   `wallet_balance_cents`.
4. На LLM-провале caller явно зовёт `refund_call` (auto-рефанда нет).

Free-модели (`charged_cents_per_call = 0`) пропускают debit, но всё равно
пишут `model_calls` для аудита. Free-tier scoring использует динамическую
free-pool цепочку (`core.llm.free_pool.runtime.get_free_chain()` — заполняется
free-pool worker'ом каждые три часа).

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

Plan tier на самой модели форсится в `quote_call` через
`core.billing.pricing.plan_allows()`.

## Observability

Каждый scoring-вызов пишет:

- `model_calls` — одна строка на LLM-вызов с `cost_cents_actual`,
  `cost_cents_charged`, `model`, `generation_id`, `status` (`tentative` /
  `charged` / `refunded`).
- `wallet_ledger` — одна строка на debit/credit-event.
- `job_scores` — per-user скор-строка, с `score_reused_from` и
  `reuse_similarity` при donor short-circuit.

Cost-canary крон (`core/maintenance/cost_canary.py`) читает `model_calls` для
детекции unfunded breach в 7-дневном окне. KPI-дашборд читает `job_scores` и
`wallet_ledger` для per-user метрик.
