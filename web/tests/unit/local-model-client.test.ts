import { describe, expect, it, vi } from "vitest";

import {
  DEFAULT_LOCAL_MODEL_BASE_URL,
  listLocalModels,
  normalizeLocalModelBaseUrl,
  saveLocalModelConfig,
  testLocalModelConnection,
} from "@/lib/local-model-client";

describe("local-model-client (UI Rules §4)", () => {
  it("defaults base URL to http://localhost:11434 and rejects invalid protocols", () => {
    expect(DEFAULT_LOCAL_MODEL_BASE_URL).toBe("http://localhost:11434");
    expect(normalizeLocalModelBaseUrl("")).toBe("http://localhost:11434");
    expect(normalizeLocalModelBaseUrl("http://localhost:11434/")).toBe(
      "http://localhost:11434",
    );
    expect(() => normalizeLocalModelBaseUrl("ftp://localhost:11434")).toThrow();
    expect(() => normalizeLocalModelBaseUrl("not-a-url")).toThrow();
  });

  it("lists models from the backend integration route when available", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          models: [
            { name: "llama3.2", size_label: "2.0 GB" },
            { name: "qwen2.5:7b" },
          ],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    const models = await listLocalModels("http://localhost:11434", {
      apiBase: "http://api.example.com",
      fetcher,
    });
    expect(fetcher).toHaveBeenCalledWith(
      "http://api.example.com/settings/local-model/models?base_url=http%3A%2F%2Flocalhost%3A11434",
      expect.objectContaining({ method: "GET" }),
    );
    expect(models).toEqual([
      { name: "llama3.2", size_label: "2.0 GB" },
      { name: "qwen2.5:7b", size_label: undefined },
    ]);
  });

  it("falls back to direct Ollama /api/tags probe when backend route is not mounted yet", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(new Response("Not Found", { status: 404 }))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            models: [{ name: "mistral:7b", size: 4 * 1024 ** 3 }],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const result = await testLocalModelConnection(
      "http://localhost:11434",
      "mistral:7b",
      { apiBase: "http://api.example.com", fetcher },
    );
    expect(result.ok).toBe(true);
    expect(result.models[0].name).toBe("mistral:7b");
    expect(result.models[0].size_label).toBe("4.0 GB");
  });

  it("reports a calm error message when the local model server is unreachable", async () => {
    const fetcher = vi.fn().mockRejectedValue(new Error("ECONNREFUSED"));
    const result = await testLocalModelConnection(
      "http://localhost:11434",
      undefined,
      { apiBase: "http://api.example.com", fetcher },
    );
    expect(result.ok).toBe(false);
    expect(result.message).toMatch(/Could not connect to http:\/\/localhost:11434/i);
  });

  it("saves config locally and forwards PUT to backend integration route", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(new Response("{}", { status: 200 }));
    const saved = await saveLocalModelConfig(
      { enabled: true, base_url: "http://localhost:11434/", model: "llama3.2" },
      { apiBase: "http://api.example.com", fetcher },
    );
    expect(saved).toEqual({
      enabled: true,
      base_url: "http://localhost:11434",
      model: "llama3.2",
    });
    expect(fetcher).toHaveBeenCalledWith(
      "http://api.example.com/settings/local-model",
      expect.objectContaining({ method: "PUT" }),
    );
  });
});
