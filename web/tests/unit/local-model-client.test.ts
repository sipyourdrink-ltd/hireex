import { describe, expect, it, vi } from "vitest";

import {
  DEFAULT_LOCAL_MODEL_BASE_URL,
  getLlmSettings,
  getLocalModelStatus,
  listLocalModels,
  normalizeLocalModelBaseUrl,
  saveLlmSettings,
  saveLocalModelConfig,
  testLocalModelConnection,
} from "@/lib/local-model-client";

describe("local-model-client (backend contract + no-AI fallback)", () => {
  it("defaults base URL to http://localhost:11434 and rejects invalid protocols", () => {
    expect(DEFAULT_LOCAL_MODEL_BASE_URL).toBe("http://localhost:11434");
    expect(normalizeLocalModelBaseUrl("")).toBe("http://localhost:11434");
    expect(normalizeLocalModelBaseUrl("http://localhost:11434/")).toBe(
      "http://localhost:11434",
    );
    expect(() => normalizeLocalModelBaseUrl("ftp://localhost:11434")).toThrow();
    expect(() => normalizeLocalModelBaseUrl("not-a-url")).toThrow();
  });

  it("reads GET /api/local-models/status with no body and falls back cleanly when offline", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            mode: "local",
            available: true,
            base_url: "http://localhost:11434",
            model: "qwen2.5:7b",
            reachable: true,
            message: "Local model is ready.",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockRejectedValueOnce(new Error("ECONNREFUSED"));

    const live = await getLocalModelStatus({
      apiBase: "http://api.example.com",
      fetcher,
    });
    expect(fetcher).toHaveBeenNthCalledWith(
      1,
      "http://api.example.com/api/local-models/status",
      expect.objectContaining({ method: "GET", credentials: "include" }),
    );
    expect(live).toEqual({
      mode: "local",
      available: true,
      base_url: "http://localhost:11434",
      model: "qwen2.5:7b",
      reachable: true,
      message: "Local model is ready.",
    });

    const fallback = await getLocalModelStatus({
      apiBase: "http://api.example.com",
      fetcher,
    });
    expect(fallback.mode).toBe("none");
    expect(fallback.available).toBe(false);
    expect(fallback.base_url).toBeNull();
    expect(fallback.model).toBeNull();
    expect(fallback.reachable).toBeNull();
    expect(fallback.message).toMatch(/No AI model/i);
  });

  it("posts to /api/local-models/test with explicit or null saved-value fields", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          ok: true,
          message: "Connected to saved server.",
          models: ["llama3.2", "qwen2.5:7b"],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    const result = await testLocalModelConnection(null, null, {
      apiBase: "http://api.example.com",
      fetcher,
    });
    expect(fetcher).toHaveBeenCalledWith(
      "http://api.example.com/api/local-models/test",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ base_url: null, model: null }),
      }),
    );
    expect(result.ok).toBe(true);
    expect(result.message).toBe("Connected to saved server.");
    expect(result.models).toEqual([
      { name: "llama3.2" },
      { name: "qwen2.5:7b" },
    ]);
  });

  it("handles 422 invalid_base_url and 403 impersonation errors without falling back", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: "invalid_base_url" }), {
          status: 422,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            detail: "Local model test is blocked during impersonation.",
          }),
          { status: 403, headers: { "Content-Type": "application/json" } },
        ),
      );

    const invalidRes = await testLocalModelConnection(
      "http://169.254.169.254",
      null,
      { apiBase: "http://api.example.com", fetcher },
    );
    expect(invalidRes.ok).toBe(false);
    expect(invalidRes.status).toBe(422);
    expect(invalidRes.error_code).toBe("invalid_base_url");

    const forbiddenRes = await testLocalModelConnection(
      "http://localhost:11434",
      "llama3.2",
      { apiBase: "http://api.example.com", fetcher },
    );
    expect(forbiddenRes.ok).toBe(false);
    expect(forbiddenRes.status).toBe(403);
    expect(forbiddenRes.message).toMatch(/impersonation/i);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("lists models through POST /api/local-models/test", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          ok: true,
          message: "Ready",
          models: ["llama3.2", "mistral:7b"],
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    const models = await listLocalModels("http://localhost:11434", {
      apiBase: "http://api.example.com",
      fetcher,
    });
    expect(fetcher).toHaveBeenCalledWith(
      "http://api.example.com/api/local-models/test",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          base_url: "http://localhost:11434",
          model: null,
        }),
      }),
    );
    expect(models).toEqual([{ name: "llama3.2" }, { name: "mistral:7b" }]);
  });

  it("falls back to direct Ollama /api/tags probe when backend route is 404 and reports calm offline errors", async () => {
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

    const offlineFetcher = vi.fn().mockRejectedValue(new Error("ECONNREFUSED"));
    const offline = await testLocalModelConnection(
      "http://localhost:11434",
      undefined,
      { apiBase: "http://api.example.com", fetcher: offlineFetcher },
    );
    expect(offline.ok).toBe(false);
    expect(offline.message).toMatch(/Could not connect to http:\/\/localhost:11434/i);
  });

  it("reads and updates GET/PUT /settings/llm with write-only own_key handling", async () => {
    const fetcher = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            mode: "own_key",
            local: { base_url: "http://localhost:11434", model: null },
            own_key: { key_set: true },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            mode: "own_key",
            local: { base_url: "http://localhost:11434", model: "llama3.2" },
            own_key: { key_set: true },
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      );

    const current = await getLlmSettings({
      apiBase: "http://api.example.com",
      fetcher,
    });
    expect(fetcher).toHaveBeenNthCalledWith(
      1,
      "http://api.example.com/settings/llm",
      expect.objectContaining({ method: "GET" }),
    );
    expect(current).toEqual({
      mode: "own_key",
      local: { base_url: "http://localhost:11434", model: null },
      own_key: { key_set: true },
    });

    const updated = await saveLlmSettings(
      {
        mode: "own_key",
        local: { base_url: "http://localhost:11434/", model: "llama3.2" },
        own_key: { key_set: true, api_key: "sk-test-write-only" },
      },
      { apiBase: "http://api.example.com", fetcher },
    );
    expect(fetcher).toHaveBeenNthCalledWith(
      2,
      "http://api.example.com/settings/llm",
      expect.objectContaining({ method: "PUT" }),
    );
    expect(updated).toEqual({
      mode: "own_key",
      local: { base_url: "http://localhost:11434", model: "llama3.2" },
      own_key: { key_set: true },
    });
    expect("api_key" in updated.own_key).toBe(false);
    expect(window.localStorage.getItem("hireex.local_model.config.v1")).not.toContain(
      "sk-test-write-only",
    );
  });

  it("saves LocalModelConfig through PUT /settings/llm with backend schema", async () => {
    const fetcher = vi.fn().mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          mode: "local",
          local: { base_url: "http://localhost:11434", model: "llama3.2" },
          own_key: { key_set: false },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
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
      "http://api.example.com/settings/llm",
      expect.objectContaining({
        method: "PUT",
        body: JSON.stringify({
          mode: "local",
          local: { base_url: "http://localhost:11434", model: "llama3.2" },
          own_key: { key_set: false },
        }),
      }),
    );

    // H7-1 / F7-1: Non-404 PUT failures surface errors instead of reporting saved.
    const failingFetcher = vi.fn().mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "invalid_base_url" }), {
        status: 422,
        headers: { "Content-Type": "application/json" },
      }),
    );
    await expect(
      saveLocalModelConfig(
        { enabled: true, base_url: "http://localhost:11434", model: "llama3.2" },
        { apiBase: "http://api.example.com", fetcher: failingFetcher },
      ),
    ).rejects.toThrow(/invalid_base_url|Could not save/i);
  });
});
