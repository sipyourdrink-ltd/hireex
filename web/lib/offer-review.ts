export type OfferPeriod = "year" | "month";

export type OfferInput = {
  id: string;
  label: string;
  amount: number | null;
  currency: string;
  period: OfferPeriod;
};

export type OfferReviewState = {
  offers: OfferInput[];
  heldThreadIds: string[];
  autoAcknowledgementIds: string[];
  activeMinutes: number;
};

export const STORAGE_KEY = "hireex.offer-review.v1";

export function emptyOfferReview(): OfferReviewState {
  return {
    offers: [
      { id: "a", label: "Offer A", amount: null, currency: "ILS", period: "year" },
      { id: "b", label: "Offer B", amount: null, currency: "ILS", period: "year" },
    ],
    heldThreadIds: [],
    autoAcknowledgementIds: [],
    activeMinutes: 0,
  };
}

export function monthlyGross(offer: OfferInput): number | null {
  if (offer.amount === null || !Number.isFinite(offer.amount) || offer.amount < 0) return null;
  return offer.period === "year" ? offer.amount / 12 : offer.amount;
}

export function compareOffers(offers: OfferInput[]): {
  status: "ok" | "mixed_currencies";
  rows: { id: string; monthly: number | null }[];
} {
  const currencies = new Set(offers.map((offer) => offer.currency.trim().toUpperCase()));
  return {
    status: currencies.size > 1 ? "mixed_currencies" : "ok",
    rows: offers.map((offer) => ({ id: offer.id, monthly: monthlyGross(offer) })),
  };
}

export function outcomeSummary(state: OfferReviewState): {
  heldConversations: number;
  conversationsPerHour: number | null;
  reason: "zero_time" | null;
} {
  const heldConversations = new Set(
    state.heldThreadIds.map((id) => id.trim()).filter(Boolean),
  ).size;
  if (state.activeMinutes === 0) {
    return { heldConversations, conversationsPerHour: null, reason: "zero_time" };
  }
  return {
    heldConversations,
    conversationsPerHour: heldConversations / (state.activeMinutes / 60),
    reason: null,
  };
}

function strings(value: unknown): string[] | null {
  return Array.isArray(value) && value.every((item) => typeof item === "string") ? value : null;
}

function parse(value: unknown): OfferReviewState | null {
  if (!value || typeof value !== "object") return null;
  const candidate = value as Partial<OfferReviewState>;
  if (!Array.isArray(candidate.offers) || candidate.offers.length !== 2) return null;
  const offers = candidate.offers.map((offer, index) => {
    if (!offer || typeof offer !== "object") return null;
    const amount = offer.amount;
    if (
      offer.id !== (index === 0 ? "a" : "b") ||
      typeof offer.label !== "string" ||
      (amount !== null && (typeof amount !== "number" || !Number.isFinite(amount) || amount < 0)) ||
      typeof offer.currency !== "string" ||
      (offer.period !== "year" && offer.period !== "month")
    ) return null;
    return { ...offer, amount };
  });
  const heldThreadIds = strings(candidate.heldThreadIds);
  const autoAcknowledgementIds = strings(candidate.autoAcknowledgementIds);
  if (
    offers.some((offer) => offer === null) ||
    heldThreadIds === null ||
    autoAcknowledgementIds === null ||
    typeof candidate.activeMinutes !== "number" ||
    !Number.isFinite(candidate.activeMinutes) ||
    candidate.activeMinutes < 0
  ) return null;
  return {
    offers: offers as OfferInput[],
    heldThreadIds,
    autoAcknowledgementIds,
    activeMinutes: candidate.activeMinutes,
  };
}

export function readOfferReview(storage: Pick<Storage, "getItem">): OfferReviewState | null {
  const raw = storage.getItem(STORAGE_KEY);
  if (raw === null) return null;
  try {
    return parse(JSON.parse(raw));
  } catch {
    return null;
  }
}

export function writeOfferReview(
  storage: Pick<Storage, "setItem">,
  state: OfferReviewState,
): void {
  storage.setItem(STORAGE_KEY, JSON.stringify(state));
}

export function deleteOfferReview(storage: Pick<Storage, "removeItem">): void {
  storage.removeItem(STORAGE_KEY);
}
