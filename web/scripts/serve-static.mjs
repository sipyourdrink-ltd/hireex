import { createReadStream, existsSync, statSync } from "node:fs";
import { createServer } from "node:http";
import { extname } from "node:path";

const root = new URL("../out/", import.meta.url);
const port = Number(process.env.PORT ?? 4173);

const TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".ico": "image/x-icon",
  ".woff2": "font/woff2",
  ".map": "application/json; charset=utf-8",
};

function resolveFile(pathname) {
  const relative = pathname === "/" ? "index.html" : pathname.replace(/^\/+/, "");
  const candidates = [new URL(relative, root)];
  if (!relative.includes(".")) {
    candidates.push(new URL(`${relative}.html`, root));
  }
  for (const target of candidates) {
    if (!target.pathname.startsWith(root.pathname)) {
      continue;
    }
    if (!existsSync(target)) {
      continue;
    }
    if (statSync(target).isDirectory()) {
      const index = new URL(
        "index.html",
        target.href.endsWith("/") ? target : new URL(`${target.href}/`),
      );
      if (existsSync(index)) {
        return index;
      }
      continue;
    }
    return target;
  }
  return null;
}

const server = createServer((request, response) => {
  let pathname;
  try {
    pathname = decodeURIComponent(new URL(request.url ?? "/", "http://127.0.0.1").pathname);
  } catch {
    response.writeHead(400, { "content-type": "text/plain; charset=utf-8" });
    response.end("Bad request");
    return;
  }
  if (pathname === "/ru/" || pathname === "/he/") {
    const locale = pathname.slice(1, 3);
    const search = new URL(request.url ?? "/", "http://127.0.0.1").search;
    response.writeHead(308, { location: `/${locale}${search}` });
    response.end();
    return;
  }
  const file = resolveFile(pathname);
  if (!file) {
    const notFound = new URL("404.html", root);
    if (existsSync(notFound)) {
      response.writeHead(404, {
        "content-type": "text/html; charset=utf-8",
        "cache-control": "no-store",
      });
      createReadStream(notFound).pipe(response);
      return;
    }
    response.writeHead(404, { "content-type": "text/plain; charset=utf-8" });
    response.end("Not found");
    return;
  }
  response.writeHead(200, {
    "content-type": TYPES[extname(file.pathname)] ?? "application/octet-stream",
    "cache-control": "no-store",
  });
  createReadStream(file).pipe(response);
});

server.listen(port, "127.0.0.1", () => {
  console.log(`Serving static export on http://127.0.0.1:${port}`);
});
