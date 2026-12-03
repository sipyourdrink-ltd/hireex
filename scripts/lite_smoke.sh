#!/usr/bin/env bash
# Lite-mode acceptance smoke test for the single HireEx image.
#
#   scripts/lite_smoke.sh [image]        # default image: hireex:lite
#
# Checks, with no key and no env file:
#   0. the image ships /app/PRIVATE-PRERELEASE.txt and
#      /app/THIRD_PARTY_NOTICES.md, and no docs/dev-notes;
#   1. one `docker run` starts the image (the documented command);
#   2. the log prints exactly one line "Open http://localhost:<port>";
#   3. time from `docker run` to that line is under 120 s; "/" answers the
#      web export's index.html, one exported (nested when possible) route
#      answers its page file and an unknown path 404 (an image built with
#      WITH_WEB=0 answers a JSON pointer to the API instead); /api/healthz
#      answers, /api/setup/status reports the first run and /api/settings
#      answers JSON; with the web export, a headless browser load of "/"
#      renders data from the API with no 404/5xx and no console error (3b);
#   4. a setting written through the API survives stop/start and a new
#      container from a retagged image on the same named volume;
#   5. no Python process opens a connection to a non-loopback address while
#      the container starts (socket audit hook, see below);
#   6. with the container cut off from every network, one discovery run
#      (POST /api/procs/ingest/action) attempts only job-board hosts and no
#      Tavily or AI-provider host.
#
# The audit hook is a throwaway sitecustomize.py mounted read-only for this
# test only; it prints "NETAUDIT <event> <host> <port>" for every
# getaddrinfo/connect a Python process makes. Nothing is sent anywhere.
# The script removes its container, volume and extra tag on exit.
set -euo pipefail

IMAGE="${1:-hireex:lite}"
PORT="${HIREEX_SMOKE_PORT:-8080}"
NAME="hireex-smoke-$$"
VOLUME="hireex-smoke-data-$$"
UPGRADE_TAG="${IMAGE%%:*}:smoke-upgrade-$$"
AUDIT_DIR="$(mktemp -d)"
BODY_FILE="$AUDIT_DIR/body"
BASE="http://127.0.0.1:$PORT"
FORBIDDEN='tavily|openrouter|openai|googleapis|11434'

cleanup() {
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker volume rm "$VOLUME" >/dev/null 2>&1 || true
    docker image rm "$UPGRADE_TAG" >/dev/null 2>&1 || true
    rm -rf "$AUDIT_DIR"
}
trap cleanup EXIT

fail() { echo "FAIL: $*" >&2; docker logs "$NAME" 2>&1 | tail -n 40 >&2 || true; exit 1; }

cat >"$AUDIT_DIR/sitecustomize.py" <<'PY'
import sys


def _audit(event, args):
    if event == "socket.getaddrinfo":
        host, port = args[0], args[1]
    elif event == "socket.connect":
        addr = args[1]
        if not isinstance(addr, tuple):
            return
        host, port = addr[0], addr[1]
    else:
        return
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    sys.stderr.write(f"NETAUDIT {event} {host} {port}\n")


sys.addaudithook(_audit)
PY

run_container() {
    # $1 = image. The documented command plus the read-only audit mount.
    docker run -d --name "$NAME" \
        -p "127.0.0.1:$PORT:$PORT" -e HIREEX_PORT="$PORT" \
        --add-host=host.docker.internal:host-gateway \
        -v "$VOLUME:/data" \
        -v "$AUDIT_DIR:/netaudit:ro" -e PYTHONPATH=/netaudit \
        "$1" >/dev/null
}

wait_ready() {
    # $1 = how many "Open" lines the log must contain; prints seconds waited.
    local want="$1" start now
    start=$(date +%s)
    while :; do
        if [ "$(docker logs "$NAME" 2>&1 | grep -cx "Open http://localhost:$PORT")" -ge "$want" ]; then
            now=$(date +%s)
            echo $((now - start))
            return 0
        fi
        now=$(date +%s)
        [ $((now - start)) -lt 180 ] || return 1
        if [ "$(docker inspect -f '{{.State.Running}}' "$NAME")" != true ]; then return 1; fi
        sleep 1
    done
}

api() { curl -sS --noproxy '*' -o "$BODY_FILE" -w '%{http_code}' "$@"; }
body() { cat "$BODY_FILE"; }

echo "== 0. notices in the image"
docker run --rm --entrypoint ls "$IMAGE" /app/PRIVATE-PRERELEASE.txt /app/THIRD_PARTY_NOTICES.md >/dev/null \
    || fail "PRIVATE-PRERELEASE.txt or THIRD_PARTY_NOTICES.md missing from /app"
if docker run --rm --entrypoint ls "$IMAGE" /app/docs/dev-notes >/dev/null 2>&1; then
    fail "docs/dev-notes reached the image"
fi
echo "notices: /app/PRIVATE-PRERELEASE.txt, /app/THIRD_PARTY_NOTICES.md; no docs/dev-notes"

docker volume create "$VOLUME" >/dev/null

echo "== 1-3. first start"
run_container "$IMAGE"
ready=$(wait_ready 1) || fail "no 'Open http://localhost:$PORT' line"
echo "time-to-ready: ${ready}s"
[ "$ready" -lt 120 ] || fail "time-to-ready ${ready}s >= 120s"
[ "$(docker logs "$NAME" 2>&1 | grep -c '^Open http')" -eq 1 ] || fail "Open line not printed exactly once"
code=$(api "$BASE/"); [ "$code" = 200 ] || fail "/ answered $code"
if docker exec "$NAME" test -f /app/web-dist/index.html; then
    # The image carries the web export: "/" is its index page, an exported
    # route resolves to its page file, an unknown path is a 404.
    docker exec "$NAME" cat /app/web-dist/index.html >"$AUDIT_DIR/index.html"
    cmp -s "$BODY_FILE" "$AUDIT_DIR/index.html" || fail "/ is not the web export's index.html"
    grep -qi '<html' "$BODY_FILE" || fail "/ is not HTML"
    # One exported page other than index/404, a nested one when there is one.
    # Prints "<route> <page file>": <route>.html, or <route>/index.html when
    # the export uses trailing slashes.
    pick=$(docker exec "$NAME" python -c "import pathlib
root = pathlib.Path('/app/web-dist')
found = []
for p in sorted(root.rglob('*.html')):
    rel = str(p.relative_to(root))
    if rel in ('index.html', '404.html') or p.name.startswith('_') or '_next' in p.parts:
        continue
    route = rel[:-len('index.html')] if rel.endswith('/index.html') else rel[:-len('.html')]
    found.append((route.count('/') > 0, '/' + route, rel))
found.sort(key=lambda f: not f[0])
print(*(found[0][1:] if found else ('', '')))")
    route=$(printf '%s' "$pick" | cut -d' ' -f1)
    page=$(printf '%s' "$pick" | cut -d' ' -f2)
    [ -n "$page" ] || fail "the web export has no page besides index.html"
    code=$(api "$BASE$route"); [ "$code" = 200 ] || fail "exported route $route answered $code"
    docker exec "$NAME" cat "/app/web-dist/$page" >"$AUDIT_DIR/page.html"
    cmp -s "$BODY_FILE" "$AUDIT_DIR/page.html" || fail "$route did not serve $page"
    code=$(api "$BASE/no-such-page-$$"); [ "$code" = 404 ] || fail "unknown path answered $code"
    echo "web UI: / is index.html, $route is $page, unknown path 404"
else
    # WITH_WEB=0: a JSON pointer to the API.
    body | grep -q '"setup_status":"/api/setup/status"' || fail "/ does not point to /api/setup/status"
    echo "no web export in this image: / is the JSON pointer"
fi
# The first API calls on a fresh volume arrive in parallel (a browser loads
# several at once); each must answer 200 while the local user is created.
python3 - "$BASE" <<'PY' || fail "parallel first API calls failed"
import sys, urllib.request
from concurrent.futures import ThreadPoolExecutor
base = sys.argv[1]
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
paths = ["/api/sources", "/api/jobs", "/api/settings", "/api/setup/status"] * 2
def get(path):
    try:
        return path, opener.open(base + path, timeout=30).status
    except urllib.error.HTTPError as exc:
        return path, exc.code
with ThreadPoolExecutor(len(paths)) as pool:
    results = list(pool.map(get, paths))
bad = [r for r in results if r[1] != 200]
print("parallel first API calls:", "all 200" if not bad else bad)
sys.exit(1 if bad else 0)
PY
code=$(api "$BASE/api/healthz"); [ "$code" = 200 ] || fail "/api/healthz answered $code"
body | grep -q '"status":"ok"' || fail "/api/healthz: $(body)"
code=$(api "$BASE/api/setup/status"); [ "$code" = 200 ] || fail "/api/setup/status answered $code"
body | grep -q '"first_run":true' || fail "not a first run: $(body)"
echo "root + setup status: ok ($(body))"
# The settings the UI loads first answer JSON under /api.
code=$(api "$BASE/api/settings"); [ "$code" = 200 ] || fail "/api/settings answered $code"
python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$BODY_FILE" || fail "/api/settings is not JSON"
echo "/api/settings: 200 JSON"

echo "== 5. no outbound connection at startup"
outbound=$(docker logs "$NAME" 2>&1 | grep '^NETAUDIT' | grep -v -E ' (127\.0\.0\.1|localhost|::1) ' || true)
[ -z "$outbound" ] || fail "outbound attempts at startup: $outbound"
echo "startup outbound attempts: none"

# 3b. The served UI in a browser: "/" renders data from the API with no
# 404/5xx response and no console error (scripts/lite_web_check.py, headless
# Chromium through Playwright, run with uv outside the project). Runs before
# step 4 switches the LLM mode, so the page makes no model-server call.
# HIREEX_SMOKE_BROWSER=0 skips it.
if docker exec "$NAME" test -f /app/web-dist/index.html && [ "${HIREEX_SMOKE_BROWSER:-1}" = 1 ]; then
    echo "== 3b. browser load of /"
    uv run --no-project --quiet --with "playwright==1.65.3" \
        python "$(dirname "$0")/lite_web_check.py" "$BASE" || fail "browser check of / failed"
fi

echo "== 4. persistence"
code=$(api -X PUT -H 'content-type: application/json' \
    -d '{"mode":"local","local":{"model":"smoke-model"}}' "$BASE/api/settings/llm")
[ "$code" = 200 ] || fail "PUT /settings/llm answered $code: $(body)"
docker stop -t 30 "$NAME" >/dev/null
docker start "$NAME" >/dev/null
wait_ready 2 >/dev/null || fail "not ready after restart"
api "$BASE/api/settings/llm" >/dev/null
body | grep -q '"model":"smoke-model"' || fail "setting lost after restart: $(body)"
echo "after stop/start: ok"

docker tag "$IMAGE" "$UPGRADE_TAG"
docker rm -f "$NAME" >/dev/null
run_container "$UPGRADE_TAG"
wait_ready 1 >/dev/null || fail "upgraded container not ready"
api "$BASE/api/settings/llm" >/dev/null
body | grep -q '"model":"smoke-model"' || fail "setting lost after upgrade: $(body)"
echo "after upgrade on the same volume: ok"

echo "== 6. one discovery run, offline"
for net in $(docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$NAME"); do
    docker network disconnect "$net" "$NAME"
done
in_container() {
    docker exec "$NAME" python -c "import json,sys,urllib.request as u
req=u.Request('http://127.0.0.1:$PORT'+sys.argv[1], data=(sys.argv[2].encode() if len(sys.argv)>2 else None), method=('POST' if len(sys.argv)>2 else 'GET'), headers={'content-type':'application/json'})
print(u.urlopen(req, timeout=10).read().decode())" "$@"
}
# Every source is off by default; the user turns them on first.
in_container /api/setup/status | grep -q '"sources_enabled":\[\]' || fail "a source is on by default"
settings_on=$(in_container /api/settings | python3 -c 'import json,sys; s=json.load(sys.stdin); s["source_enabled"]={k: True for k in ("greenhouse","lever","ashby","remoteok")}; print(json.dumps(s))')
in_container /api/settings "$settings_on" >/dev/null
in_container /api/procs/ingest/action '{"action":"start"}' >/dev/null
for _ in $(seq 1 90); do
    state=$(in_container /api/procs/ingest | python3 -c 'import json,sys; print(json.load(sys.stdin).get("state",""))')
    [ "$state" = running ] || break
    sleep 2
done
echo "ingest state: $state"
# The ingest child logs into the proc ring buffer, not the container log.
proc_log=$(in_container '/api/procs/ingest/logs?tail=500' | python3 -c 'import json,sys; print("\n".join(l["text"] for l in json.load(sys.stdin)["lines"]))')
printf '%s\n' "$proc_log" | grep -E 'ingest fan-out|unavailable|Error|error' | head -n 8 || true
hosts=$( { docker logs "$NAME" 2>&1; printf '%s\n' "$proc_log"; } | grep -o 'NETAUDIT .*' | awk '{print $3}' | sort -u | grep -v -E '^(127\.0\.0\.1|localhost|::1)$' || true)
echo "non-loopback hosts attempted: ${hosts:-none}"
if printf '%s\n' "$hosts" | grep -q -E "$FORBIDDEN"; then
    fail "Tavily / AI-provider host attempted"
fi
echo "PASS"
