#!/bin/sh
# Boot one Hireex Lite image on a fresh volume and verify it for real.
#
#   sh scripts/lite_smoke.sh hireex:ci-amd64
#   sh scripts/lite_smoke.sh hireex:ci-arm64 linux/arm64
#
# Checks: readiness with migrations applied, the static export and one of its
# hashed assets, one API call, no connection string in the logs, and refusal of
# an invalid remote+passwordless configuration. The container and volume are
# always removed afterwards.
set -eu

IMAGE=${1:-hireex:candidate}
PLATFORM=${2:-}
TIMEOUT=${HIREEX_SMOKE_TIMEOUT:-240}
NAME="hireex-smoke-$$"
VOLUME="hireex-smoke-$$"
OUT=$(mktemp -d)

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
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    docker volume rm "$VOLUME" >/dev/null 2>&1 || true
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

say "starting $IMAGE on a fresh volume"
# shellcheck disable=SC2086
docker run -d --name "$NAME" $platform_args \
    -p "127.0.0.1::8080" -v "$VOLUME:/data" -e HIREEX_PORT=8080 "$IMAGE" >/dev/null \
    || fail "container did not start"

published_port() {
    mapping=$(docker port "$NAME" 8080/tcp | head -n 1)
    PORT=${mapping##*:}
    case "$PORT" in
        '' | *[!0-9]*) fail "could not determine the published port from '$mapping'" ;;
    esac
}

published_port
say "host port $PORT"

wait_for_ready() {
    waited=0
    while [ "$waited" -lt "$TIMEOUT" ]; do
        if docker container inspect --format '{{.State.Running}}' "$NAME" 2>/dev/null | grep -q true; then
            status=$(curl -sS -o "$OUT/body" -w '%{http_code}' "http://127.0.0.1:$PORT/api/healthz" 2>/dev/null || true)
            if [ "$status" = "200" ] && grep -q '"ready": *true' "$OUT/body"; then
                return 0
            fi
        fi
        waited=$((waited + 1))
        sleep 1
    done
    docker logs --tail 60 "$NAME" >&2 2>&1 || true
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

say "checking refusal of invalid remote+passwordless configuration"
set +e
# shellcheck disable=SC2086  # platform args are intentionally split
docker run --rm $platform_args -e HIREEX_ALLOW_REMOTE=true \
    -e HIREEX_LOCAL_SINGLE_USER=true "$IMAGE" >"$OUT/refusal" 2>&1
refusal_status=$?
set -e
[ "$refusal_status" -ne 0 ] || fail "invalid configuration was accepted"
grep -q "remote access requires authenticated mode" "$OUT/refusal" \
    || fail "invalid configuration failed without the expected refusal message"
say "invalid configuration refused"

say "PASS for $IMAGE${PLATFORM:+ ($PLATFORM)}"
