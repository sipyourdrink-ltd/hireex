import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AppleModelStatus, OllamaModelFields } from "@/components/local-ai-settings";

function response(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function options(id: string) {
  return {
    models: [{ id, label: id, installed: true, download_bytes: null }],
    recommended_model: id,
    reachable: true,
    server_memory_gb: null,
    error: null,
  };
}

afterEach(() => vi.unstubAllGlobals());

describe("local AI catalog lifecycle", () => {
  it("translates an Apple readiness reason and links to the actual setup guide", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(response({ providers: [{ id: "apple_local", available: false, unavailable_reason: "binary_missing" }] }))));
    render(<AppleModelStatus locale="ru" />);
    expect(await screen.findByText(/На Mac не установлен нативный помощник Hireex/)).toBeInTheDocument();
    expect(screen.queryByText("binary_missing")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Настроить Apple Foundation Models" })).toHaveAttribute("href", "https://github.com/sipyourdrink-ltd/hireex/blob/main/native/apple-foundation/README.md");
  });

  it("uses helpful generic copy for an unknown Apple reason", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(response({ providers: [{ id: "apple_local", available: false, unavailable_reason: "unrecognized_backend_detail" }] }))));
    render(<AppleModelStatus locale="en" />);
    expect(await screen.findByText("Readiness could not be confirmed. Follow the setup guide, then check again.")).toBeInTheDocument();
    expect(screen.queryByText("unrecognized_backend_detail")).not.toBeInTheDocument();
  });

  it("ignores an older catalog after the draft Ollama address changes", async () => {
    let finishOld: ((value: Response) => void) | undefined;
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = new URL(String(input), "http://localhost");
      if (url.searchParams.get("base_url") === "http://old-host:11434") {
        return new Promise<Response>((resolve) => { finishOld = resolve; });
      }
      return Promise.resolve(response(options("new-host-model:latest")));
    });
    vi.stubGlobal("fetch", fetchMock);
    const { rerender } = render(<OllamaModelFields locale="en" baseUrl="http://old-host:11434" model="new-host-model:latest" onModelChange={() => undefined} />);
    expect(screen.getByText("Checking the Ollama server…")).toBeInTheDocument();
    await waitFor(() => expect(finishOld).toBeDefined());
    rerender(<OllamaModelFields locale="en" baseUrl="http://new-host:11434" model="new-host-model:latest" onModelChange={() => undefined} />);
    await screen.findByRole("option", { name: /new-host-model:latest/ });
    await act(async () => { finishOld?.(response(options("old-host-model:latest"))); });
    expect(screen.queryByRole("option", { name: /old-host-model:latest/ })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Model")).toHaveValue("new-host-model:latest");
    expect(screen.getByRole("button", { name: "Already installed" })).toBeDisabled();
  });

  it("reports a malformed model catalog and supports a refresh", async () => {
    const user = userEvent.setup();
    let valid = false;
    vi.stubGlobal("fetch", vi.fn(() => Promise.resolve(response(valid ? options("installed:v2") : { models: "invalid" }))));
    render(<OllamaModelFields locale="en" baseUrl="http://localhost:11434" model="installed:v2" onModelChange={() => undefined} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("The model list could not load");
    expect(screen.getByLabelText("Ollama model ID")).toHaveValue("installed:v2");
    valid = true;
    await user.click(screen.getByRole("button", { name: "Refresh models" }));
    expect(await screen.findByRole("option", { name: /installed:v2/ })).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("does not claim Apple readiness when its check fails and can retry", async () => {
    const user = userEvent.setup();
    let reachable = false;
    vi.stubGlobal("fetch", vi.fn(() => reachable
      ? Promise.resolve(response({ providers: [{ id: "apple_local", available: true }] }))
      : Promise.reject(new Error("network failure"))));
    render(<AppleModelStatus locale="en" />);
    expect(await screen.findByText("Apple Foundation Models is not ready on this server.")).toBeInTheDocument();
    expect(screen.queryByText("Apple Foundation Models is ready on the configured Mac.")).not.toBeInTheDocument();
    reachable = true;
    await user.click(screen.getByRole("button", { name: "Check availability" }));
    expect(await screen.findByText("Apple Foundation Models is ready on the configured Mac.")).toBeInTheDocument();
  });
});
