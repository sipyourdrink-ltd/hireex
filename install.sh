#!/bin/sh
# Hireex Lite installer.
#
#   sh install.sh
#   HIREEX_VERSION=v0.8.0 sh install.sh
#
# Requirements: a running local Docker engine (Docker Desktop or Docker Engine)
# and curl. The installer never overwrites an existing container, and never
# accepts a wrong platform, a wrong archive checksum, a malformed or
# mismatched pinned digest, a malformed health timeout, or a container that
# is not actually healthy. An existing data volume is refused by default;
# set HIREEX_REUSE_VOLUME=1 to explicitly opt in to reusing it for a
# same-volume upgrade (only when no container exists). A reused volume is
# never deleted or reinitialized, including during failure cleanup.
#
# Environment:
#   HIREEX_IMAGE            image name (default ghcr.io/sipyourdrink-ltd/hireex-oss)
#   HIREEX_VERSION          image tag (default v0.8.0; ignored with an archive)
#   HIREEX_PLATFORM         amd64|arm64 (default from uname -m; override for tests)
#   HIREEX_IMAGE_DIGEST     expected platform or multi-arch manifest digest;
#                           must be exactly "sha256:" + 64 lowercase hex chars.
#                           When set and no archive is given, the image is
#                           pulled by digest ($IMAGE@$HIREEX_IMAGE_DIGEST) and
#                           the pulled image's RepoDigest is verified.
#                           With an archive, the archive is verified by
#                           HIREEX_CHECKSUM only; HIREEX_IMAGE_DIGEST then
#                           verifies the *loaded* image identity (its
#                           RepoDigest), never a remote manifest.
#   HIREEX_ARCHIVE          local image archive (.tar) for offline install
#   HIREEX_CHECKSUM         sha256 of HIREEX_ARCHIVE (required with an archive)
#   HIREEX_PORT             host loopback port (default 8080)
#   HIREEX_REMOVED_BOARDS   optional board exclusions, e.g. greenhouse:example
#   HIREEX_CONTACT          optional public operator contact sent to job boards
#   HIREEX_CONTAINER        container name (default hireex)
#   HIREEX_VOLUME           data volume name (default hireex-lite-data)
#   HIREEX_REUSE_VOLUME     set to 1 to reuse an existing volume on upgrade;
#                           any other value (or unset) refuses an existing volume
#   HIREEX_HEALTH_TIMEOUT   seconds to wait for readiness (default 180);
#                           must be a positive integer
set -eu

IMAGE=${HIREEX_IMAGE:-ghcr.io/sipyourdrink-ltd/hireex-oss}
VERSION=${HIREEX_VERSION:-v0.8.0}
PORT=${HIREEX_PORT:-8080}
CONTAINER=${HIREEX_CONTAINER:-hireex}
VOLUME=${HIREEX_VOLUME:-hireex-lite-data}
HEALTH_TIMEOUT=${HIREEX_HEALTH_TIMEOUT:-180}
ARCHIVE=${HIREEX_ARCHIVE:-}
CHECKSUM=${HIREEX_CHECKSUM:-}
EXPECTED_DIGEST=${HIREEX_IMAGE_DIGEST:-}
REUSE_VOLUME=${HIREEX_REUSE_VOLUME:-}

say() {
    printf 'hireex-install: %s\n' "$*"
}

die() {
    printf 'hireex-install: error: %s\n' "$*" >&2
    exit 1
}

created_container=false
created_volume=false

# Remove only what this run actually created. `created_container` is set only
# after this run's `docker run` succeeds and `created_volume` only after
# this run's `docker volume create` creates a new volume, so cleanup can
# never delete another run's container or a pre-existing/reused volume.
# A successful install never reaches cleanup.
cleanup_failed_install() {
    if [ "$created_container" = "true" ]; then
        docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
    fi
    if [ "$created_volume" = "true" ]; then
        docker volume rm "$VOLUME" >/dev/null 2>&1 || true
    fi
}

trap 'cleanup_failed_install; exit 130' INT
trap 'cleanup_failed_install; exit 143' TERM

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

# HEALTH_TIMEOUT must be a positive integer; anything else is refused before
# any Docker work. The length bound keeps the integer within shell test range.
case "$HEALTH_TIMEOUT" in
    '' | *[!0-9]*)
        die "HIREEX_HEALTH_TIMEOUT must be a positive integer, got: $HEALTH_TIMEOUT"
        ;;
esac
if [ "${#HEALTH_TIMEOUT}" -gt 9 ]; then
    die "HIREEX_HEALTH_TIMEOUT must be a positive integer, got: $HEALTH_TIMEOUT"
fi
if [ "$HEALTH_TIMEOUT" -eq 0 ]; then
    die "HIREEX_HEALTH_TIMEOUT must be a positive integer, got: $HEALTH_TIMEOUT"
fi

# EXPECTED_DIGEST must be exactly "sha256:" + 64 lowercase hex chars.
# Substring, truncated, long, uppercase, or malformed values are refused
# before any pull or load, so they can never match a real RepoDigest by
# accident and no image is fetched from a malformed pin.
if [ -n "$EXPECTED_DIGEST" ]; then
    case "$EXPECTED_DIGEST" in
        sha256:*)
            _digest_hex=${EXPECTED_DIGEST#sha256:}
            ;;
        *)
            _digest_hex=""
            ;;
    esac
    case "$_digest_hex" in
        "" | *[!0-9a-f]*)
            die "HIREEX_IMAGE_DIGEST must be sha256: followed by exactly 64 lowercase hex characters"
            ;;
    esac
    if [ "${#_digest_hex}" -ne 64 ]; then
        die "HIREEX_IMAGE_DIGEST must be sha256: followed by exactly 64 lowercase hex characters"
    fi
fi

command -v docker >/dev/null 2>&1 || die "Docker is required; install Docker Desktop or Docker Engine"
docker info >/dev/null 2>&1 || die "the local Docker engine is not running or not reachable"
command -v curl >/dev/null 2>&1 || die "curl is required"

# An existing container is always refused, even when reusing a volume.
if docker container inspect "$CONTAINER" >/dev/null 2>&1; then
    die "a container named $CONTAINER already exists; refusing to overwrite it"
fi

# An existing volume is refused by default. With HIREEX_REUSE_VOLUME=1 the
# volume is reused as-is (upgrade path); it is never deleted or reinitialized,
# including on failure cleanup (its existence is recorded by volume_reused so
# it is never marked as created by this run).
volume_reused=false
if docker volume inspect "$VOLUME" >/dev/null 2>&1; then
    if [ "$REUSE_VOLUME" = "1" ]; then
        volume_reused=true
        say "reusing existing data volume $VOLUME"
    else
        die "a volume named $VOLUME already exists; refusing to overwrite it (set HIREEX_REUSE_VOLUME=1 to reuse it for an upgrade)"
    fi
fi

RESOLVED_IMAGE="$IMAGE:$VERSION"
# When a digest is pinned and no archive is given, the digest itself selects
# the image: pull the exact pinned image, not merely the tag. The archive
# path always stays tag-based under its checksum guard.
PULL_REF="$RESOLVED_IMAGE"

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
    if [ -n "$EXPECTED_DIGEST" ]; then
        PULL_REF="$IMAGE@$EXPECTED_DIGEST"
    fi
    say "pulling $PULL_REF for linux/$PLATFORM"
    docker pull --platform "linux/$PLATFORM" "$PULL_REF" >/dev/null \
        || die "could not pull $PULL_REF"
fi

if [ -n "$EXPECTED_DIGEST" ]; then
    # Verify the image this run actually obtained: its RepoDigest entries,
    # compared as whole strings in memory. For a pulled image, RepoDigest
    # entries are "<name>@sha256:<64 hex>"; fall back to the multi-arch
    # manifest digest (exact whole-string) only for the pulled (non-archive)
    # path. For an archive, only the loaded image's own RepoDigest proves the
    # loaded bits — a remote manifest is not proof, so fail honestly rather
    # than silently accepting unreadable archive identity.
    digests=$(docker image inspect --format '{{join .RepoDigests "\n"}}' "$PULL_REF" 2>/dev/null) \
        || die "could not inspect $PULL_REF"
    digest_matches=false
    # Compare whole entries only, in memory. The trailing newline guarantees
    # the final entry is processed even if the output lacks one, and the
    # empty "entry" from the extra newline can never equal the expected
    # "<name>@sha256:<hex>" string. `while` runs in a subshell, so the match
    # flag is observed from the printed result in the status variable.
    if [ "$(printf '%s\n' "$digests" | while IFS= read -r entry; do
        if [ "$entry" = "$IMAGE@$EXPECTED_DIGEST" ]; then
            printf 'matched\n'
        fi
    done)" = "matched" ]; then
        digest_matches=true
    fi
    if [ "$digest_matches" = "false" ]; then
        if [ -n "$ARCHIVE" ]; then
            die "archive image does not carry the pinned digest; the archive is guarded by HIREEX_CHECKSUM only"
        elif docker buildx version >/dev/null 2>&1; then
            manifest_digest=$(docker buildx imagetools inspect "$RESOLVED_IMAGE" 2>/dev/null \
                | awk '/^Digest:/ {print $2; exit}') || manifest_digest=""
            if [ "$manifest_digest" = "$EXPECTED_DIGEST" ]; then
                digest_matches=true
            fi
        fi
    fi
    [ "$digest_matches" = "true" ] \
        || die "image digest does not match the expected pinned digest"
fi

# Only create (and own) the volume when it did not pre-exist. A pre-existing
# volume that an explicit reuse was declined on already died; a reused volume
# is never re-marked created; and if another process won the create race the
# volume is no longer considered this run's to delete.
if [ "$volume_reused" = "false" ] && ! docker volume inspect "$VOLUME" >/dev/null 2>&1; then
    say "creating data volume $VOLUME"
    docker volume create "$VOLUME" >/dev/null || die "could not create volume $VOLUME"
    created_volume=true
fi

say "starting container $CONTAINER on 127.0.0.1:$PORT"
# `created_container` is set only after this run's `docker run` succeeds, so a
# failed run never deletes a container that another process created meanwhile.
if ! docker run -d --pull=never \
    --name "$CONTAINER" \
    --restart unless-stopped \
    --platform "linux/$PLATFORM" \
    -p "127.0.0.1:$PORT:8080" \
    -v "$VOLUME:/data" \
    -e HIREEX_PORT=8080 \
    -e HIREEX_REMOVED_BOARDS \
    -e HIREEX_CONTACT \
    "$PULL_REF" >/dev/null; then
    cleanup_failed_install
    die "the container could not be started"
fi
created_container=true

say "waiting for readiness (timeout ${HEALTH_TIMEOUT}s)"
waited=0
ready=false
# curl -fsS fails on any non-200 status, so the marker checks below only run
# against HTTP 200 responses carrying the readiness payload. Every probe is
# bounded by --connect-timeout 5 and --max-time 10 so HIREEX_HEALTH_TIMEOUT
# is a real overall bound and a stalled socket cannot hang the installer.
while [ "$waited" -lt "$HEALTH_TIMEOUT" ]; do
    if ! docker container inspect --format '{{.State.Running}}' "$CONTAINER" 2>/dev/null \
        | grep -q true; then
        say "container exited before becoming ready"
        break
    fi
    if curl -fsS --connect-timeout 5 --max-time 10 "http://127.0.0.1:$PORT/api/healthz" 2>/dev/null \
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

# Require HTTP 200 (via curl -f) plus the Hireex static-export marker,
# bounded by --connect-timeout 5 and --max-time 10.
if ! curl -fsS --connect-timeout 5 --max-time 10 "http://127.0.0.1:$PORT/" 2>/dev/null | grep -q "Hireex"; then
    say "the static export is not served; recent logs:"
    docker logs --tail 40 "$CONTAINER" >&2 2>&1 || true
    cleanup_failed_install
    die "installation failed: static export check failed"
fi

say "Hireex is running. Open http://localhost:$PORT"
