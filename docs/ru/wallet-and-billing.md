# Кошелёк и биллинг

## Обзор

Биллинговая поверхность HireEx трекает спенд, форсит квоты планов и управляет
пополнениями кошелька через ledger-систему с атомарными операциями и advisory
lock'ами. Платёжный провайдер (Lemon Squeezy) занимается подписками и разовыми
кредитами; каталог цен форсит дефолтную накрутку 5x над rack-ставкой OpenRouter.

## Ключевые концепции

### Примитивы кошелька

Четыре атомарные операции сериализуют конкурентный доступ через
`pg_advisory_xact_lock` и row-level `FOR UPDATE` (`core/billing/wallet.py`):

1. **`quote_call(user_id, model, session)`** (line 312-485)
   - Pre-flight оценка: проверка плана (free отказывает на платных),
     Plus→Pro taster-квота, баланс кошелька.
   - Вставляет tentative-строку `model_calls` со `status='tentative'`.
   - Возвращает `CallQuote(model, charged_cents_per_call, plan_tier)` или
     поднимает `InsufficientFunds`, `PlanTierError`, `TasterQuotaExceeded`.
   - **Gap**: нет рефанда, если генерация упала после quote — caller должен
     явно вызвать `refund_call()`.

2. **`consume_call(user_id, model, generation_id, session)`** (line 488-635)
   - Финализирует tentative-строку, дебетит кошелёк, append в `wallet_ledger`.
   - `FOR UPDATE` на `wallet_balance_cents` для сериализации.
   - Поднимает `CallNotFound` если tentative нет; `InsufficientFunds` если
     баланс уплыл.
   - **Gap**: предполагает уникальность `generation_id` глобально.

3. **`topup(user_id, amount_cents, source, session)`** (line 720-850)
   - Добавляет кредит, пишет `TOPUP` в ledger.
   - Source: `"lemon_squeezy"` или `"stripe"` (под будущих провайдеров).
   - Атомарно балансит и ledger в одной транзакции.
   - Вызывается из webhook-handler'а Lemon Squeezy на успешный платёж.

4. **`refund_call(user_id, call_id, session)`** (line 978-1100)
   - Реверсит charged-строку `model_calls`, кредитит кошелёк, пишет `REFUND`.
   - Только если `status == 'charged'` (антидабл-рефанд).

**Гарантия concurrency**: `pg_advisory_xact_lock(user_id_as_int)` сериализует
все четыре per-user (line 169-174). Две конкурентные wallet-операции на одного
юзера не работают параллельно.

### Каталог цен

`core/billing/pricing.py` определяет `CATALOG` (line 52-139), dict slug →
`ModelEntry`:

```python
ModelEntry(
    display="Claude Haiku 4.5",
    tier_min="plus",
    markup=5.0,
    rack_cents_per_call=0.12,
    charged_cents_per_call=1,
)
```

**Markup floor** (`assert_charged_meets_markup_floor()`, line 240-270):

- Каждая платная модель: `charged_cents_per_call >= ceil(rack_cents_per_call *
  markup)`.
- Дефолт 5.0x (`DEFAULT_MARKUP`, line 22).
- Free-модели: `markup=0.0`, `charged_cents_per_call=0`.
- Инвариант проверяется на бутстрапе и в `tests/unit/test_pricing_drift.py`.
- **Gap**: нет runtime re-check после админ-апдейта — полагается на ручной
  test-rerun.

### Тарифы

`core/billing/plans.py` (line 39-44, `Plan` enum) — три тарифа:

| Тариф | Цена/мес | Queries Max | Runs/день | Ranked/день | Agents | Adv. Edit | Retention | Monthly Credit |
|---|---|---|---|---|---|---|---|---|
| Free | $0 | 1 | 1 | 3 | ✗ | False | 7 д | 0¢ |
| Plus | $9 | 3 | 2 | 30 | ✗ | "partial" | 30 д | $5 |
| Pro | $29 | ∞ | 4 | ∞ | ✓ | True | 180 д | $25 |

(См. `DEFAULT_PLANS`, line 100-134.)

**Tier enforcement**:

- `plan_allows(plan, model)` (pricing.py line 189-201): Free могут только free,
  Plus/Pro — что угодно.
- `at_least(actual, required)` (plans.py line 51-67): хелпер ранкинга через
  `PLAN_ORDER`.

### Plus → Pro tasters

Plus может потратить до cap'а Pro-моделей в цикле. Счётчик
`pro_taster_quota_used_in_cycle` (wallet line 378-412):

- **Default quota**: `PLUS_PRO_TASTER_QUOTA_DEFAULT = 30` (line 141, тюнинг
  через `Settings.billing.plus_pro_taster_quota`).
- **Decay**: `PLUS_PRO_TASTER_DECAY = (30, 20, 10)` (line 145):
  - Цикл 1: 30, цикл 2: 20, цикл 3+: 10.
- Поднимает `TasterQuotaExceeded` в `quote_call()` если Plus превысил.

**Gap**: граница цикла привязана к `created_at` подписки; неясно, сбрасывает ли
mid-cycle billing event счётчик.

### Интеграция с OpenRouter

Per-user provisioning ключей и cost-lookup (`core/billing/openrouter.py`):

- **Provisioning** (`provision_user_key()`, line 115+): каждый юзер получает
  sub-key с лейблом `"hireex-u-{uid_hex}"` (`label_for_user()`, line 91-102).
- **Cost lookup**: вызовы OR `/api/models`. Кэш не реализован (MT-031).
- **BYOK fallback**: при пользовательском ключе — он, иначе master.
- **MT-892 ContextVar**: `or_generation_id` коррелирует user-вызовы с OR-логом.
- **Redacted errors** (`OpenRouterManagementError`, line 43-53): bearer-токены
  в сообщениях вырезаются.

**Gap**: нет авто-ротации/ревокации sub-ключей.

### Платёжный провайдер (Lemon Squeezy)

Webhook-driven обработка подписок и пополнений (`core/billing/lemonsqueezy.py`):

- **Webhook verify** (`verify_webhook()`, line 195+): HMAC-SHA256 + tolerance
  300 сек (`_MAX_WEBHOOK_AGE_SECONDS = 300`, line 132).
- **Subscription events** (`process_event()` kind `"subscription"`): на смену
  состояния LS-подписки.
- **Top-up events** (`"wallet_topup"`): на разовые кредиты ($5/$10/$25/$50).
- **Variant mapping**: `_variant_for_plan()`, `_variant_for_topup()`.
- **Refund policy**: маркируется в `wallet_ledger` с reason; баланс кредитуется
  атомарно в `topup()` с source `"refund"`.

**Gap**: нет авто-reconciliation активных LS-подписок с БД;
`reconcile_active_subscriptions()` — scaffold (MT-13 TODO).

### Ledger и snapshots

`wallet_ledger` трекает все мутации: `SPEND`, `TOPUP`, `REFUND`. Колонки:
`user_id`, `amount_cents`, `reason`, `created_at`. Связанные `invoice_snapshots`
хранят monthly snapshots для бухгалтерии и churn-аналитики.

**Gap**: нет авто-retention-политики; старые строки живут вечно.

## Открытые вопросы

1. **Dynamic model discovery** (MT-031): hardcoded free-модели; нужен
   ежедневный health-checked top-3 refresh из
   `/api/frontend/models/find?order=top-weekly`.
2. **LS reconciliation** (MT-13): кронверзия `reconcile_active_subscriptions()`.
3. **Sub-key rotation**: нет авто-ротации; рассмотреть expiration + refresh.
4. **Cycle boundary semantics**: MT-25 decay — формальная спецификация
   границы.

## Связанные файлы

- `core/billing/wallet.py` (1192 строки) — атомарные операции, locking, квоты.
- `core/billing/pricing.py` (287 строк) — каталог, markup floor.
- `core/billing/plans.py` (275 строк) — тарифы, кэш.
- `core/billing/openrouter.py` — provisioning, cost lookup.
- `core/billing/lemonsqueezy.py` — webhook'и.
- `core/db/models.py` — `users`, `model_calls`, `wallet_ledger`,
  `invoice_snapshots`.
