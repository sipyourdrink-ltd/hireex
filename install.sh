#!/bin/sh
# Hireex Lite installer.
#
#   sh install.sh
#   HIREEX_VERSION=0.1.0 sh install.sh
#
# Requirements: a running local Docker engine (Docker Desktop or Docker Engine)
# and curl. The installer never overwrites an existing container or volume, and
# it never accepts a wrong platform, a wrong archive checksum, or a container
# that is not actually healthy.
#
# Environment:
#   HIREEX_IMAGE            image name (default hireex/hireex)
#   HIREEX_VERSION          image tag (default latest; ignored with an archive)
#   HIREEX_PLATFORM         amd64|arm64 (default from uname -m; override for tests)
#   HIREEX_IMAGE_DIGEST     expected sha256:<digest> of the pulled image
#   HIREEX_ARCHIVE          local image archive (.tar) for offline install
#   HIREEX_CHECKSUM         sha256 of HIREEX_ARCHIVE (required with an archive)
#   HIREEX_PORT             host loopback port (default 8080)
#   HIREEX_CONTAINER        container name (default hireex)
#   HIREEX_VOLUME           data volume name (default hireex-lite-data)
#   HIREEX_HEALTH_TIMEOUT   seconds to wait for readiness (default 180)
set -eu

IMAGE=${HIREEX_IMAGE:-hireex/hireex}
VERSION=${HIREEX_VERSION:-latest}
PORT=${HIREEX_PORT:-8080}
CONTAINER=${HIREEX_CONTAINER:-hireex}
VOLUME=${HIREEX_VOLUME:-hireex-lite-data}
HEALTH_TIMEOUT=${HIREEX_HEALTH_TIMEOUT:-180}
ARCHIVE=${HIREEX_ARCHIVE:-}
CHECKSUM=${HIREEX_CHECKSUM:-}
EXPECTED_DIGEST=${HIREEX_IMAGE_DIGEST:-}

say() {
    printf 'hireex-install: %s\n' "$*"
}

die() {
    printf 'hireex-install: error: %s\n' "$*" >&2
    exit 1
}

created_container=false
created_volume=false

cleanup_failed_install() {
    if [ "$created_container" = "true" ]; then
        docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    fi
    if [ "$created_volume" = "true" ]; then
        docker volume rm "$VOLUME" >/dev/null 2>&1 || true
    fi
}

sha256_of() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print $1}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print $1}'
    else
        die "sha256sum or shasum is required"
    fi
}

detect_platform() {
    machine=$(uname -m)
    case "$machine" in
        x86_64 | amd64) printf 'amd64\n' ;;
        arm64 | aarch64) printf 'arm64\n' ;;
        *) die "unsupported platform $machine; Hireex ships linux/amd64 and linux/arm64 only" ;;
    esac
}

PLATFORM=${HIREEX_PLATFORM:-$(detect_platform)}
case "$PLATFORM" in
    amd64 | arm64) ;;
    *) die "unsupported platform $PLATFORM; Hireex ships linux/amd64 and linux/arm64 only" ;;
esac

command -v docker >/dev/null 2>&1 || die "Docker is required; install Docker Desktop or Docker Engine"
docker info >/dev/null 2>&1 || die "the local Docker engine is not running or not reachable"
command -v curl >/dev/null 2>&1 || die "curl is required"

if docker container inspect "$CONTAINER" >/dev/null 2>&1; then
    die "a container named $CONTAINER already exists; refusing to overwrite it"
fi
if docker volume inspect "$VOLUME" >/dev/null 2>&1; then
    die "a volume named $VOLUME already exists; refusing to overwrite it"
fi

RESOLVED_IMAGE="$IMAGE:$VERSION"

if [ -n "$ARCHIVE" ]; then
    [ -f "$ARCHIVE" ] || die "archive not found: $ARCHIVE"
    [ -n "$CHECKSUM" ] || die "HIREEX_CHECKSUM is required with HIREEX_ARCHIVE"
    say "verifying archive checksum"
    actual=$(sha256_of "$ARCHIVE")
    if [ "$actual" != "$CHECKSUM" ]; then
        die "archive checksum mismatch; refusing to install"
    fi
    say "loading image archive"
    docker load -i "$ARCHIVE" >/dev/null || die "could not load $ARCHIVE"
    loaded_platform=$(docker image inspect --format '{{.Architecture}}' "$RESOLVED_IMAGE" 2>/dev/null) \
        || die "archive did not provide $RESOLVED_IMAGE"
    if [ "$loaded_platform" != "$PLATFORM" ]; then
        die "archive is linux/$loaded_platform but this host needs linux/$PLATFORM"
    fi
else
    say "pulling $RESOLVED_IMAGE for linux/$PLATFORM"
    docker pull --platform "linux/$PLATFORM" "$RESOLVED_IMAGE" >/dev/null \
        || die "could not pull $RESOLVED_IMAGE"
fi

if [ -n "$EXPECTED_DIGEST" ]; then
    digests=$(docker image inspect --format '{{join .RepoDigests "\n"}}' "$RESOLVED_IMAGE" 2>/dev/null) \
        || die "could not inspect $RESOLVED_IMAGE"
    case "$digests" in
        *"$EXPECTED_DIGEST"*) ;;
        *) die "image digest does not match the expected pinned digest" ;;
    esac
fi

say "creating data volume $VOLUME"
docker volume create "$VOLUME" >/dev/null || die "could not create volume $VOLUME"
created_volume=true

say "starting container $CONTAINER on 127.0.0.1:$PORT"
created_container=true
if ! docker run -d \
    --name "$CONTAINER" \
    --restart unless-stopped \
    --platform "linux/$PLATFORM" \
    -p "127.0.0.1:$PORT:8080" \
    -v "$VOLUME:/data" \
    -e HIREEX_PORT=8080 \
    "$RESOLVED_IMAGE" >/dev/null; then
    cleanup_failed_install
    die "the container could not be started"
fi

say "waiting for readiness (timeout ${HEALTH_TIMEOUT}s)"
waited=0
ready=false
while [ "$waited" -lt "$HEALTH_TIMEOUT" ]; do
    if ! docker container inspect --format '{{.State.Running}}' "$CONTAINER" 2>/dev/null \
        | grep -q true; then
        say "container exited before becoming ready"
        break
    fi
    if curl -fsS "http://127.0.0.1:$PORT/api/healthz" 2>/dev/null \
        | grep -q '"ready": *true'; then
        ready=true
        break
    fi
    waited=$((waited + 1))
    sleep 1
done

if [ "$ready" != "true" ]; then
    say "the container did not become healthy; recent logs:"
    docker logs --tail 40 "$CONTAINER" >&2 2>&1 || true
    cleanup_failed_install
    die "installation failed: the container did not become healthy"
fi

if ! curl -fsS "http://127.0.0.1:$PORT/" 2>/dev/null | grep -q "Hireex"; then
    say "the static export is not served; recent logs:"
    docker logs --tail 40 "$CONTAINER" >&2 2>&1 || true
    cleanup_failed_install
    die "installation failed: static export check failed"
fi

say "Hireex is running. Open http://localhost:$PORT"
