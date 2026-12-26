#!/bin/sh
# Boot one Hireex Lite image in normal and demo mode on separate fresh volumes.
#
#   sh scripts/lite_smoke.sh hireex:ci-amd64
#   sh scripts/lite_smoke.sh hireex:ci-arm64 linux/arm64
#
# Checks: readiness with migrations applied, the static export and one of its
# hashed assets, one API call, no connection string in the logs, and refusal of
# an invalid remote+passwordless configuration. Demo mode must load its synthetic
# seed, serve exactly three read-only MCP tools, and refuse provider writes.
# Only the test containers, volumes and temporary seed are removed afterwards.
set -eu

IMAGE=${1:-hireex:candidate}
PLATFORM=${2:-}
TIMEOUT=${HIREEX_SMOKE_TIMEOUT:-240}
OUT=$(mktemp -d)
SMOKE_TOKEN=${OUT##*/}
NAME="hireex-smoke-$$-$SMOKE_TOKEN"
VOLUME="$NAME"
DEMO_NAME="$NAME-demo"
DEMO_VOLUME="$VOLUME-demo"
REFUSAL_NAME="$NAME-refusal"

say() {
    printf 'hireex-smoke: %s\n' "$*"
}

fail() {
    printf 'hireex-smoke: FAIL: %s\n' "$*" >&2
    if [ -n "${PORT:-}" ]; then
        printf 'hireex-smoke: last response body:\n' >&2
        cat "$OUT/body" >&2 2>/dev/null || true
        printf '\n' >&2
    fi
    exit 1
}

cleanup() {
    for resource in "$DEMO_NAME" "$NAME" "$REFUSAL_NAME"; do
        resource_owner=$(docker container inspect --format '{{index .Config.Labels "ai.hireex.smoke"}}' "$resource" 2>/dev/null || true)
        if [ "$resource_owner" = "$SMOKE_TOKEN" ]; then
            docker rm -f "$resource" >/dev/null 2>&1 || true
        fi
    done
    for resource in "$DEMO_VOLUME" "$VOLUME"; do
        resource_owner=$(docker volume inspect --format '{{index .Labels "ai.hireex.smoke"}}' "$resource" 2>/dev/null || true)
        if [ "$resource_owner" = "$SMOKE_TOKEN" ]; then
            docker volume rm "$resource" >/dev/null 2>&1 || true
        fi
    done
    rm -rf "$OUT"
}
trap cleanup EXIT INT TERM

command -v docker >/dev/null 2>&1 || fail "Docker is required"
command -v curl >/dev/null 2>&1 || fail "curl is required"
docker info >/dev/null 2>&1 || fail "the Docker engine is not reachable"

platform_args=
if [ -n "$PLATFORM" ]; then
    platform_args="--platform $PLATFORM"
fi

create_test_volume() {
    if docker volume inspect "$1" >/dev/null 2>&1; then
        fail "test volume already exists: $1"
    fi
    docker volume create --label "ai.hireex.smoke=$SMOKE_TOKEN" "$1" >/dev/null \
        || fail "could not create test volume"
    resource_owner=$(docker volume inspect --format '{{index .Labels "ai.hireex.smoke"}}' "$1")
    [ "$resource_owner" = "$SMOKE_TOKEN" ] || fail "test volume ownership could not be verified"
}

say "starting $IMAGE on a fresh volume"
create_test_volume "$VOLUME"
# shellcheck disable=SC2086
docker run -d --name "$NAME" --label "ai.hireex.smoke=$SMOKE_TOKEN" $platform_args \
    -p "127.0.0.1::8080" -v "$VOLUME:/data" -e HIREEX_PORT=8080 "$IMAGE" >/dev/null \
    || fail "container did not start"

published_port() {
    mapping=$(docker port "${1:-$NAME}" 8080/tcp | head -n 1)
    PORT=${mapping##*:}
    case "$PORT" in
        '' | *[!0-9]*) fail "could not determine the published port from '$mapping'" ;;
    esac
}

published_port
say "host port $PORT"

wait_for_ready() {
    container_name=${1:-$NAME}
    waited=0
    while [ "$waited" -lt "$TIMEOUT" ]; do
        if docker container inspect --format '{{.State.Running}}' "$container_name" 2>/dev/null | grep -q true; then
            status=$(curl -sS -o "$OUT/body" -w '%{http_code}' "http://127.0.0.1:$PORT/api/healthz" 2>/dev/null || true)
            if [ "$status" = "200" ] && grep -q '"ready": *true' "$OUT/body"; then
                return 0
            fi
        fi
        waited=$((waited + 1))
        sleep 1
    done
    docker logs --tail 60 "$container_name" >&2 2>&1 || true
    return 1
}

wait_for_ready || fail "readiness did not become true within ${TIMEOUT}s"
say "readiness true with migrations and static export verified"

status=$(curl -sS -o "$OUT/setup" -w '%{http_code}' "http://127.0.0.1:$PORT/api/setup/status")
[ "$status" = "200" ] || fail "/api/setup/status returned $status"
grep -q '"first_run"' "$OUT/setup" || fail "/api/setup/status is missing first_run"
say "API call /api/setup/status returned 200"

status=$(curl -sS -o "$OUT/index" -w '%{http_code}' "http://127.0.0.1:$PORT/")
[ "$status" = "200" ] || fail "the static root returned $status"
grep -q "Hireex" "$OUT/index" || fail "the static root does not contain Hireex"

asset=$(grep -o '/_next/static/[^"]*' "$OUT/index" | head -n 1 || true)
[ -n "$asset" ] || fail "the static root references no hashed asset"
status=$(curl -sS -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT$asset")
[ "$status" = "200" ] || fail "asset $asset returned $status"
say "static export and asset $asset served"

# Check the exact standalone files without contacting an employer.
find_dir=$(dirname "$0")/../web/public/find
for part in index.html engine.js find.js find.css; do
    path=$part
    if [ "$part" = index.html ]; then path=""; fi
    status=$(curl -sS -o "$OUT/$part" -w '%{http_code}' "http://127.0.0.1:$PORT/find/$path")
    [ "$status" = "200" ] || fail "/find/$path returned $status"
    cmp -s "$OUT/$part" "$find_dir/$part" || fail "first search file differs: $part"
done
say "first search page and assets served"

docker logs "$NAME" >"$OUT/log" 2>&1 || true
if grep -q 'postgresql+asyncpg://hireex:' "$OUT/log"; then
    fail "the startup log contains the database connection string"
fi
say "startup log contains no database connection string"

say "restarting the container on the same volume"
docker restart "$NAME" >/dev/null || fail "container did not restart"
published_port
wait_for_ready || fail "readiness did not recover after a restart"
status=$(curl -sS -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/")
[ "$status" = "200" ] || fail "the static root returned $status after a restart"
say "restart on the same volume is healthy"

status=$(curl -sS -o "$OUT/body" -w '%{http_code}' \
    -H 'Content-Type: application/json' \
    --data '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
    "http://127.0.0.1:$PORT/mcp/demo")
[ "$status" = "404" ] || fail "normal mode /mcp/demo returned $status instead of 404"
say "demo MCP is absent in normal mode"

say "checking refusal of invalid remote+passwordless configuration"
set +e
# shellcheck disable=SC2086  # platform args are intentionally split
docker run --rm --name "$REFUSAL_NAME" --label "ai.hireex.smoke=$SMOKE_TOKEN" $platform_args -e HIREEX_ALLOW_REMOTE=true \
    -e HIREEX_LOCAL_SINGLE_USER=true "$IMAGE" >"$OUT/refusal" 2>&1
refusal_status=$?
set -e
[ "$refusal_status" -ne 0 ] || fail "invalid configuration was accepted"
grep -q "remote access requires authenticated mode" "$OUT/refusal" \
    || fail "invalid configuration failed without the expected refusal message"
say "invalid configuration refused"

say "starting demo mode with a fresh volume and a read-only synthetic seed"
mkdir "$OUT/seed"
cat >"$OUT/seed/jobs.json" <<'SEED'
[
  {
    "synthetic": true,
    "source": "demo-seed",
    "source_job_id": "synthetic-image-001",
    "url": "https://example.invalid/hireex-smoke-job",
    "title": "Synthetic Demo Image Engineer",
    "company": "Synthetic Image Works",
    "location": "Remote - Synthetic",
    "work_type": "remote",
    "description": "Synthetic posting used only by the container image smoke.",
    "attribution": "Synthetic image smoke fixture"
  }
]
SEED
chmod 755 "$OUT/seed"
chmod 644 "$OUT/seed/jobs.json"
# The entrypoint creates its own per-volume database, Redis and JWT secrets.
create_test_volume "$DEMO_VOLUME"
# shellcheck disable=SC2086  # platform args are intentionally split
docker run -d --name "$DEMO_NAME" --label "ai.hireex.smoke=$SMOKE_TOKEN" $platform_args \
    -p "127.0.0.1::8080" -v "$DEMO_VOLUME:/data" \
    -v "$OUT/seed:/seed:ro" -e HIREEX_PORT=8080 \
    -e HIREEX_DEMO_MODE=true -e HIREEX_LOCAL_SINGLE_USER=false \
    -e HIREEX_ALLOW_REMOTE=true -e HIREEX_DEMO_SEED=/seed "$IMAGE" >/dev/null \
    || fail "demo container did not start"
published_port "$DEMO_NAME"
wait_for_ready "$DEMO_NAME" || fail "demo readiness did not become true within ${TIMEOUT}s"

# Validate actual HTTP response bodies with the Python shipped in the image;
# the smoke host still needs only Docker and curl.
check_demo_json() {
    docker exec -i "$DEMO_NAME" python -c '
import json
import sys
from uuid import UUID

body = json.load(sys.stdin)
check = sys.argv[1]
expected_tools = ["demo_status", "get_demo_job", "list_demo_jobs"]
if check == "health":
    assert body["ready"] is True
    assert body["checks"]["demo_seed"] is True
elif check == "blocked":
    assert body["detail"] == "demo mode: this operation is disabled"
else:
    assert body["jsonrpc"] == "2.0" and body["id"] == 1
    assert "error" not in body
    result = body["result"]
    if check == "tools":
        tools = result["tools"]
        assert len(tools) == 3
        assert sorted(tool["name"] for tool in tools) == expected_tools
    else:
        assert result["isError"] is False
        content = result["content"]
        assert len(content) == 1 and content[0]["type"] == "text"
        data = json.loads(content[0]["text"])
        if check == "status":
            assert data["mode"] == "demo" and data["read_only"] is True
            assert data["source"] == "demo-seed" and data["jobs"] == 1
            assert data["tools"] == expected_tools
        elif check in {"jobs", "job"}:
            if check == "jobs":
                assert data["total"] == 1 and data["page"] == 1 and data["limit"] == 1
                assert len(data["jobs"]) == 1
                job = data["jobs"][0]
            else:
                job = data
                assert job["id"] == sys.argv[2]
                assert job["description"] == "Synthetic posting used only by the container image smoke."
            job_id = str(UUID(job["id"]))
            assert job["synthetic"] is True and job["source"] == "demo-seed"
            assert job["title"] == "Synthetic Demo Image Engineer"
            assert job["company"] == "Synthetic Image Works"
            assert job["url"] == "https://example.invalid/hireex-smoke-job"
            if check == "jobs":
                print(job_id)
        else:
            raise AssertionError("unknown demo response check")
' "$1" "${2:-}" <"$OUT/body" || fail "demo $1 response did not match the expected contract"
}

check_demo_json health
say "demo readiness and synthetic seed are healthy"

demo_rpc() {
    status=$(curl -sS --connect-timeout 5 --max-time 15 \
        -o "$OUT/body" -w '%{http_code}' -H 'Content-Type: application/json' \
        --data "$2" "http://127.0.0.1:$PORT/mcp/demo")
    [ "$status" = "200" ] || fail "demo $1 returned HTTP $status"
    check_demo_json "$1" "${3:-}"
}

demo_rpc tools '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
demo_rpc status '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"demo_status","arguments":{}}}'
DEMO_JOB_ID=$(demo_rpc jobs '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_demo_jobs","arguments":{"page":1,"limit":1}}}')
demo_job_request=$(printf '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"get_demo_job","arguments":{"job_id":"%s"}}}' "$DEMO_JOB_ID")
demo_rpc job "$demo_job_request" "$DEMO_JOB_ID"
say "demo MCP serves exactly three tools and reads the seeded posting list and detail"

status=$(curl -sS --connect-timeout 5 --max-time 15 \
    -o "$OUT/body" -w '%{http_code}' -X PUT -H 'Content-Type: application/json' \
    --data '{"provider":"none"}' "http://127.0.0.1:$PORT/api/llm/settings")
[ "$status" = "403" ] || fail "demo provider write returned $status instead of 403"
check_demo_json blocked
say "demo provider writes are refused"

docker logs "$DEMO_NAME" >"$OUT/demo-log" 2>&1 || true
if grep -q 'postgresql+asyncpg://hireex:' "$OUT/demo-log"; then
    fail "the demo startup log contains the database connection string"
fi

say "PASS for $IMAGE${PLATFORM:+ ($PLATFORM)}"
