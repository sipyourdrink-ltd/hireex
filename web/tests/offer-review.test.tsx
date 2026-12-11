import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { OfferReview, OfferReviewGate } from "@/components/applications";
import {
  compareOffers,
  monthlyGross,
  outcomeSummary,
  readOfferReview,
  STORAGE_KEY,
  writeOfferReview,
  type OfferReviewState,
} from "@/lib/offer-review";

const base: OfferReviewState = {
  offers: [
    { id: "a", label: "Offer A", amount: 480000, currency: "ILS", period: "year" },
    { id: "b", label: "Offer B", amount: 42000, currency: "ILS", period: "month" },
  ],
  heldThreadIds: ["employer:role"],
  autoAcknowledgementIds: [],
  activeMinutes: 60,
};

afterEach(() => {
  localStorage.clear();
  vi.unstubAllGlobals();
});

describe("offer comparison", () => {
  it("normalizes confirmed annual gross base over twelve months", () => {
    expect(monthlyGross(base.offers[0])).toBe(40000);
    expect(monthlyGross(base.offers[1])).toBe(42000);
  });

  it("marks mixed currencies incomparable and preserves input order", () => {
    const offers = [base.offers[0], { ...base.offers[1], currency: "USD" }];
    expect(compareOffers(offers)).toEqual({
      status: "mixed_currencies",
      rows: [
        { id: "a", monthly: 40000 },
        { id: "b", monthly: 42000 },
      ],
    });
  });
});

describe("private outcome worksheet", () => {
  it("counts one held conversation per employer-role thread and ignores acknowledgements", () => {
    expect(outcomeSummary({
      ...base,
      heldThreadIds: ["employer:role", "employer:role", "other:role"],
      autoAcknowledgementIds: ["employer:auto"],
      activeMinutes: 60,
    })).toEqual({ heldConversations: 2, conversationsPerHour: 2, reason: null });
  });

  it("does not calculate a ratio when active time is zero", () => {
    expect(outcomeSummary({ ...base, activeMinutes: 0 })).toEqual({
      heldConversations: 1,
      conversationsPerHour: null,
      reason: "zero_time",
    });
  });
});

it("saves locally, makes no network request, and deletes data while explaining exports", () => {
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  const first = render(<OfferReview locale="en" />);
  fireEvent.change(screen.getByLabelText("Offer A gross base"), { target: { value: "480000" } });
  fireEvent.change(screen.getByLabelText("Offer B gross base"), { target: { value: "42000" } });
  fireEvent.change(screen.getByLabelText("Offer B period"), { target: { value: "month" } });
  fireEvent.change(screen.getByLabelText("Held employer-role threads"), { target: { value: "employer:role" } });
  fireEvent.change(screen.getByLabelText("Auto-acknowledgements"), { target: { value: "employer:auto" } });
  fireEvent.change(screen.getByLabelText("Active minutes"), { target: { value: "60" } });
  fireEvent.click(screen.getByRole("button", { name: "Save locally" }));
  expect(readOfferReview(localStorage)).toEqual({
    ...base,
    autoAcknowledgementIds: ["employer:auto"],
  });
  expect(fetch).not.toHaveBeenCalled();
  expect(screen.getByTestId("offer-monthly-a")).toHaveTextContent("40000");
  expect(screen.getByTestId("offer-monthly-b")).toHaveTextContent("42000");

  first.unmount();
  render(<OfferReview locale="en" />);
  expect(screen.getByLabelText("Offer A gross base")).toHaveValue(480000);
  fireEvent.click(screen.getByRole("button", { name: "Delete local worksheet" }));
  expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
  expect(readOfferReview(localStorage)).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent(
    "Local worksheet deleted. Exported copies are not affected.",
  );
  expect(fetch).not.toHaveBeenCalled();
});

it("gates both URLs on the active Offer view and retains the saved worksheet on reload", () => {
  writeOfferReview(localStorage, {
    ...base,
    offers: [{ ...base.offers[0], amount: 360000 }, base.offers[1]],
  });
  const view = render(<OfferReviewGate locale="en" status="offer" query="" />);
  expect(screen.getByLabelText("Offer A gross base")).toHaveValue(360000);

  view.rerender(<OfferReviewGate locale="en" status="offer" query="view=applied" />);
  expect(screen.queryByLabelText("Offer A gross base")).not.toBeInTheDocument();
  expect(readOfferReview(localStorage)?.offers[0].amount).toBe(360000);

  view.rerender(<OfferReviewGate locale="en" status="next" query="view=offer" />);
  expect(screen.getByLabelText("Offer A gross base")).toHaveValue(360000);
  view.unmount();
  const reloaded = render(<OfferReviewGate locale="en" status="next" query="view=offer" />);
  expect(screen.getByLabelText("Offer A gross base")).toHaveValue(360000);

  reloaded.rerender(<OfferReviewGate locale="en" status="applied" query="" />);
  expect(screen.queryByLabelText("Offer A gross base")).not.toBeInTheDocument();
});

it("shows a mixed-currency warning instead of a ranking", () => {
  render(<OfferReview locale="en" />);
  fireEvent.change(screen.getByLabelText("Offer A gross base"), { target: { value: "480000" } });
  fireEvent.change(screen.getByLabelText("Offer B gross base"), { target: { value: "42000" } });
  fireEvent.change(screen.getByLabelText("Offer B currency"), { target: { value: "USD" } });
  expect(screen.getByRole("alert")).toHaveTextContent(
    "Mixed currencies: comparison is not ranked.",
  );
});

it("keeps blank minutes unsaved and still accepts an explicit zero", () => {
  writeOfferReview(localStorage, {
    ...base,
    offers: [{ ...base.offers[0], amount: 360000 }, base.offers[1]],
  });
  const view = render(<OfferReview locale="en" />);
  const minutes = screen.getByLabelText("Active minutes");
  const save = screen.getByRole("button", { name: "Save locally" });

  fireEvent.change(minutes, { target: { value: "" } });
  fireEvent.click(save);
  expect(minutes).toHaveValue(null);
  expect(readOfferReview(localStorage)?.activeMinutes).toBe(60);
  expect(screen.getByRole("alert")).toHaveTextContent(/enter.*minutes/i);
  expect(screen.queryByText(/\/h$/)).not.toBeInTheDocument();

  fireEvent.change(minutes, { target: { value: "0" } });
  fireEvent.click(save);
  view.unmount();
  render(<OfferReview locale="en" />);
  expect(screen.getByLabelText("Active minutes")).toHaveValue(0);
  expect(screen.getByLabelText("Offer A gross base")).toHaveValue(360000);
});

it("allows typing comma-separated conversation and acknowledgement threads", async () => {
  const user = userEvent.setup();
  render(<OfferReview locale="en" />);
  await user.type(screen.getByLabelText("Held employer-role threads"), "a, b");
  await user.type(screen.getByLabelText("Auto-acknowledgements"), "c, d");
  await user.click(screen.getByRole("button", { name: "Save locally" }));

  expect(readOfferReview(localStorage)?.heldThreadIds).toEqual(["a", "b"]);
  expect(readOfferReview(localStorage)?.autoAcknowledgementIds).toEqual(["c", "d"]);
});

it("retains the saved worksheet when a gross amount is negative", () => {
  writeOfferReview(localStorage, base);
  const view = render(<OfferReview locale="en" />);

  fireEvent.change(screen.getByLabelText("Offer A gross base"), { target: { value: "-1" } });
  fireEvent.click(screen.getByRole("button", { name: "Save locally" }));

  expect(readOfferReview(localStorage)).toEqual(base);
  expect(screen.getByRole("alert")).toHaveTextContent(/enter.*gross amounts/i);
  view.unmount();
  render(<OfferReview locale="en" />);
  expect(screen.getByLabelText("Offer A gross base")).toHaveValue(480000);
  expect(screen.getByLabelText("Active minutes")).toHaveValue(60);
});
