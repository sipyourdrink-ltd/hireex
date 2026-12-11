import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";

import { PackSubscriptionPanel } from "@/components/pack-subscription";

const indexUrl = "https://publisher.example.invalid/index.json";
const endpoint = "/api/settings/pack-subscription";
const config = { index_url: indexUrl, regions: ["eu"], role_families: ["engineering"], interval_hours: 24 };

afterEach(() => vi.unstubAllGlobals());

it("saves an explicit URL, refreshes only on demand, and pauses on a bad signature", async () => {
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json(null))
    .mockResolvedValueOnce(Response.json({ config, paused: false }))
    .mockResolvedValueOnce(Response.json({ config, paused: true, last_error: "Signature mismatch." }));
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
  const refresh = await screen.findByRole("button", { name: "Update now" });
  expect(request.mock.calls[1][1]).toMatchObject({ method: "PUT", body: JSON.stringify(config) });
  expect(request.mock.calls[1][0]).toBe(endpoint);
  expect(request).toHaveBeenCalledTimes(2);

  await user.click(refresh);
  await screen.findByText("Signature mismatch.");
  expect(refresh).toBeDisabled();
  expect(request.mock.calls[2][0]).toBe(`${endpoint}/refresh`);
});

it("requires a keep-or-remove choice before deleting a subscription", async () => {
  const request = vi.fn()
    .mockResolvedValueOnce(Response.json({ config, paused: false }))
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
