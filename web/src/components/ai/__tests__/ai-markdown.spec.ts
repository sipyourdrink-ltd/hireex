/* MT-870 — snapshot test for the safe markdown renderer.
 *
 * The vitest config (web/vitest.config.ts) runs in node, picks up
 * ``src/**slash**__tests__/**slash**.spec.ts``, and ships no jsdom / RTL
 * setup. Rather than expand the harness for one test, we render to
 * static HTML via ``react-dom/server`` and snapshot the string. That
 * still pins the contract that matters for MT-870:
 *
 *   - ``react-markdown`` emits the expected element tree.
 *   - ``rehype-sanitize`` strips ``<script>``-shaped payloads even
 *     when the LLM tries to slip them in via raw HTML inside the
 *     markdown body.
 *   - ``rehype-external-links`` adds ``rel="nofollow noopener
 *     noreferrer" target="_blank"`` to outbound links.
 *
 * Switching to ``.spec.ts`` (no JSX) lets us stay inside the existing
 * vitest include glob; the component is invoked via
 * ``React.createElement`` so the file does not require JSX transform
 * support that the node-only runner does not load.
 */
import * as React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { AiMarkdown } from "../ai-markdown";

describe("AiMarkdown", () => {
  it("renders headings, lists, and code blocks", () => {
    const content = [
      "# Title",
      "",
      "Some **bold** text and `inline` code.",
      "",
      "- one",
      "- two",
      "",
      "```ts",
      "const x = 1;",
      "```",
    ].join("\n");
    const html = renderToStaticMarkup(
      React.createElement(AiMarkdown, { content }),
    );
    expect(html).toMatchSnapshot();
  });

  it("strips script tags injected via raw HTML", () => {
    const content = "Hello\n\n<script>alert('xss')</script>\n\nWorld";
    const html = renderToStaticMarkup(
      React.createElement(AiMarkdown, { content }),
    );
    expect(html).not.toContain("<script");
    expect(html).not.toContain("alert(");
  });

  it("forces nofollow + target on outbound links", () => {
    const content = "[click](https://example.com)";
    const html = renderToStaticMarkup(
      React.createElement(AiMarkdown, { content }),
    );
    expect(html).toContain('href="https://example.com"');
    expect(html).toContain('rel="nofollow noopener noreferrer"');
    expect(html).toContain('target="_blank"');
  });
});
