import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { PackSubscriptionPanel } from "@/components/pack-subscription";

const indexUrl = "https://publisher.example.invalid/index.json";
const endpoint = "/api/settings/pack-subscription";
const config = { index_url: indexUrl, regions: ["eu"], role_families: ["engineering"], interval_hours: 24 };
const publisherKey = "01".repeat(32);
const previewId = "00000000-0000-4000-8000-000000000001";
const configured = {
  config, paused: false, last_error: null, last_success_at: null,
  pinned_publisher_key: null, pending_publisher_key: null, pending_preview_id: null,
};
const pending = { ...configured, pending_publisher_key: publisherKey, pending_preview_id: previewId };
const pinned = { ...configured, pinned_publisher_key: publisherKey, last_success_at: "2026-01-01T10:00:00Z" };
const scheduledPaused = "Scheduled updates are paused until you confirm the first import.";

afterEach(() => vi.unstubAllGlobals());

it("saves an explicit URL and previews only on demand while scheduled updates are paused", async () => {
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json(null))
    .mockResolvedValueOnce(Response.json(configured))
    .mockResolvedValueOnce(Response.json({ ...configured, last_error: "Signature mismatch." }));
  vi.stubGlobal("fetch", request);
  const user = userEvent.setup();
  render(<PackSubscriptionPanel locale="en" />);

  await screen.findByText("Subscription is off.");
  expect(request).toHaveBeenCalledTimes(1);
  expect(request.mock.calls[0][0]).toBe(endpoint);
  await user.type(screen.getByLabelText("HTTPS index URL"), indexUrl);
  await user.type(screen.getByLabelText("Regions, separated by commas"), "eu");
  await user.type(screen.getByLabelText("Role families, separated by commas"), "engineering");
  await user.type(screen.getByRole("spinbutton"), "24");
  await user.click(screen.getByRole("button", { name: "Save subscription" }));
  const preview = await screen.findByRole("button", { name: "Preview publisher key" });
  expect(screen.getByText(scheduledPaused)).toBeVisible();
  expect(request.mock.calls[1][1]).toMatchObject({ method: "PUT", body: JSON.stringify(config) });
  expect(request.mock.calls[1][0]).toBe(endpoint);
  expect(request).toHaveBeenCalledTimes(2);

  await user.click(preview);
  await screen.findByText("Signature mismatch.");
  expect(preview).toBeEnabled();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(request).toHaveBeenNthCalledWith(3, `${endpoint}/refresh`, expect.objectContaining({
    method: "POST", body: undefined,
  }));
});

it("shows the exact preview before import and confirms only that preview", async () => {
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json(configured))
    .mockResolvedValueOnce(Response.json(pending))
    .mockResolvedValueOnce(Response.json(pinned))
    .mockResolvedValueOnce(Response.json({ ...pinned, last_success_at: "2026-01-02T10:00:00Z" }));
  const importsChanged = vi.fn();
  vi.stubGlobal("fetch", request);
  const user = userEvent.setup();
  render(<PackSubscriptionPanel locale="en" onImportsChanged={importsChanged} />);

  await user.click(await screen.findByRole("button", { name: "Preview publisher key" }));
  const dialog = within(await screen.findByRole("dialog", { name: "Review publisher key" }));
  expect(dialog.getByText(indexUrl)).toBeVisible();
  expect(dialog.getByText(publisherKey)).toBeVisible();
  expect(dialog.getByText(/independent channel/)).toBeVisible();
  expect(request).toHaveBeenCalledTimes(2);
  expect(request).toHaveBeenNthCalledWith(2, `${endpoint}/refresh`, expect.objectContaining({
    method: "POST", body: undefined,
  }));
  expect(importsChanged).not.toHaveBeenCalled();

  await user.click(dialog.getByRole("button", { name: "Confirm import" }));
  const refresh = await screen.findByRole("button", { name: "Update now" });
  expect(screen.getByText(publisherKey)).toBeVisible();
  expect(screen.queryByText(scheduledPaused)).not.toBeInTheDocument();
  expect(request).toHaveBeenNthCalledWith(3, `${endpoint}/refresh`, expect.objectContaining({
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ confirm_publisher_key: publisherKey, preview_id: previewId }),
  }));
  expect(importsChanged).toHaveBeenCalledTimes(1);

  await user.click(refresh);
  expect(request).toHaveBeenNthCalledWith(4, `${endpoint}/refresh`, expect.objectContaining({
    method: "POST", body: undefined,
  }));
  expect(importsChanged).toHaveBeenCalledTimes(2);
});

it("retrieves a pending preview on load, preserves it on dismissal, and cancels without importing", async () => {
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json(pending))
    .mockResolvedValueOnce(new Response(null, { status: 503 }))
    .mockResolvedValueOnce(Response.json(configured));
  const importsChanged = vi.fn();
  vi.stubGlobal("fetch", request);
  const user = userEvent.setup();
  render(<PackSubscriptionPanel locale="en" onImportsChanged={importsChanged} />);

  const review = await screen.findByRole("button", { name: "Review publisher key" });
  await user.click(review);
  expect(await screen.findByText(publisherKey)).toBeVisible();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(review).toHaveFocus();
  expect(request).toHaveBeenCalledTimes(1);

  await user.click(review);
  const cancel = screen.getByRole("button", { name: "Cancel" });
  await user.click(cancel);
  expect(await screen.findByRole("alert")).toHaveTextContent("The subscription request failed");
  expect(screen.getByText(publisherKey)).toBeVisible();
  expect(cancel).toBeEnabled();
  await user.click(cancel);
  await screen.findByRole("button", { name: "Preview publisher key" });
  expect(screen.queryByText(publisherKey)).not.toBeInTheDocument();
  expect(screen.getByText(scheduledPaused)).toBeVisible();
  expect(request).toHaveBeenCalledTimes(3);
  for (const count of [2, 3]) {
    expect(request).toHaveBeenNthCalledWith(count, `${endpoint}/preview`, expect.objectContaining({
      method: "DELETE", body: undefined,
    }));
  }
  expect(importsChanged).not.toHaveBeenCalled();
});

it("requires another review after the server rejects a stale preview", async () => {
  const newKey = "02".repeat(32);
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json(pending))
    .mockResolvedValueOnce(new Response(null, { status: 409 }))
    .mockResolvedValueOnce(Response.json({
      ...pending, pending_publisher_key: newKey, pending_preview_id: "00000000-0000-4000-8000-000000000002",
    }));
  const importsChanged = vi.fn();
  vi.stubGlobal("fetch", request);
  const user = userEvent.setup();
  render(<PackSubscriptionPanel locale="en" onImportsChanged={importsChanged} />);

  await user.click(await screen.findByRole("button", { name: "Review publisher key" }));
  await user.click(screen.getByRole("button", { name: "Confirm import" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This preview is out of date");
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(request).toHaveBeenNthCalledWith(3, endpoint, expect.objectContaining({ cache: "no-store" }));

  await user.click(screen.getByRole("button", { name: "Review publisher key" }));
  expect(await screen.findByText(newKey)).toBeVisible();
  expect(screen.queryByText(publisherKey)).not.toBeInTheDocument();
  expect(request).toHaveBeenCalledTimes(3);
  expect(importsChanged).not.toHaveBeenCalled();
});

it("keeps an already-pinned subscription paused after a signature mismatch", async () => {
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json(pinned))
    .mockResolvedValueOnce(Response.json({ ...pinned, paused: true, last_error: "Signature mismatch." }));
  const importsChanged = vi.fn();
  vi.stubGlobal("fetch", request);
  const user = userEvent.setup();
  render(<PackSubscriptionPanel locale="en" onImportsChanged={importsChanged} />);

  const refresh = await screen.findByRole("button", { name: "Update now" });
  await user.click(refresh);
  expect(await screen.findByText("Signature mismatch.")).toBeVisible();
  expect(refresh).toBeDisabled();
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  expect(importsChanged).not.toHaveBeenCalled();
});

it("requires a keep-or-remove choice before deleting a subscription", async () => {
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json(configured))
    .mockResolvedValueOnce(new Response(null, { status: 204 }));
  vi.stubGlobal("fetch", request);
  const user = userEvent.setup();
  render(<PackSubscriptionPanel locale="en" />);

  await user.click(await screen.findByRole("button", { name: "Remove subscription" }));
  await screen.findByRole("dialog", { name: "Choose what to keep" });
  expect(request).toHaveBeenCalledTimes(1);
  await user.click(screen.getByRole("button", { name: "Keep imported items" }));
  await screen.findByText("Subscription is off.");
  expect(request.mock.calls[1][0]).toBe(endpoint);
  expect(request.mock.calls[1][1]).toMatchObject({ method: "DELETE", body: '{"keep_imported":true}' });
});
