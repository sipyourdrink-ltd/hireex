#!/usr/bin/env python3
"""Exercise published Lite releases on disposable, native GitHub-hosted Linux runners."""

import argparse
import hashlib
import http.client
import json
import os
import platform
import re
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import UUID, uuid4

PROJECT = "sipyourdrink-ltd/hireex"
IMAGE = f"ghcr.io/{PROJECT}-oss"
PORT = 18080


def pins(prefix="", values=None):
    values = os.environ if values is None else values
    tag, digest, checksum = (values[prefix + key] for key in ("TAG", "DIGEST", "INSTALLER_SHA256"))
    if prefix and not any((tag, digest, checksum)):
        return None
    if not (
        re.fullmatch(r"v[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}", tag)
        and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
        and re.fullmatch(r"[0-9a-f]{64}", checksum)
    ):
        raise SystemExit("Supply a version tag, image index digest and installer SHA-256 together")
    return tag, digest, checksum


def read_pins_file(path):
    """Read only the six reviewed input values; never interpret file contents as code."""
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise SystemExit("Use a regular published-pins JSON file of at most 4096 bytes")

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate pin")
            result[key] = value
        return result

    try:
        document = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (ValueError, UnicodeError):
        raise SystemExit("Invalid published-pins JSON") from None
    required = {
        "tag",
        "digest",
        "installer_sha256",
        "previous_tag",
        "previous_digest",
        "previous_installer_sha256",
    }
    if (
        not isinstance(document, dict)
        or set(document) != required
        or not all(isinstance(value, str) for value in document.values())
    ):
        raise SystemExit("Published pins must contain exactly the six string inputs")
    values = {key.upper(): value for key, value in document.items()}
    pins(values=values)
    pins("PREVIOUS_", values=values)
    return values


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch(release, arch):
    tag, digest, checksum = release
    ref = f"refs/tags/{tag}"
    repo = f"https://github.com/{PROJECT}.git"
    refs = subprocess.check_output(
        ["git", "ls-remote", "--exit-code", "--tags", repo, ref, ref + "^{}"], text=True
    )
    objects = {name: oid for oid, name in map(str.split, refs.splitlines())}
    commit = objects.get(ref + "^{}", objects[ref])
    assert re.fullmatch(r"[0-9a-f]{40}", commit)
    installer = Path(f"../{tag}.sh")
    url = f"https://raw.githubusercontent.com/{PROJECT}/{commit}/install.sh"
    subprocess.run(["curl", "-q", "-fsS", "--max-time", "30", "-o", installer, url], check=True)
    assert sha256(installer) == checksum, "installer checksum mismatch"
    index = subprocess.check_output(
        ["docker", "buildx", "imagetools", "inspect", "--raw", f"{IMAGE}:{tag}"]
    )
    assert "sha256:" + hashlib.sha256(index).hexdigest() == digest, "tag digest mismatch"
    (manifest,) = (
        m["digest"]
        for m in json.loads(index)["manifests"]
        if m["platform"]["os"] == "linux" and m["platform"]["architecture"] == arch
    )
    print(f"\n### {tag} · linux/{arch}\n\n- Source `{commit}`\n- Installer `{checksum}`")
    print(f"- Index `{digest}`\n- Platform manifest `{manifest}`")
    return commit


def request(path, payload=None):
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    try:
        if payload:
            connection.request(
                "PUT", path, json.dumps(payload), {"Content-Type": "application/json"}
            )
        else:
            connection.request("GET", path)
        response = connection.getresponse()
        assert response.status == 200, f"{path} HTTP {response.status}"
        return response.read()
    finally:
        connection.close()


def verify(tag, commit, volume, marker):
    (container,) = json.loads(docker("container", "inspect", volume))
    (mount,) = container["Mounts"]
    assert mount["Type"] == "volume" and mount["Name"] == volume and mount["Destination"] == "/data"
    assert container["NetworkSettings"]["Ports"] == {
        "8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(PORT)}]
    }
    deadline = time.monotonic() + 180
    while True:
        try:
            health = json.loads(request("/api/healthz"))
            break
        except (OSError, http.client.HTTPException, AssertionError):
            if time.monotonic() >= deadline:
                raise
            time.sleep(1)
    assert health["build"] == {"sha": commit, "version": tag[1:]}
    assert health["ready"] is True
    assert all(health["checks"][key] is True for key in ("database", "migrations", "static"))
    index = request("/")
    assert b"Hireex" in index
    asset = re.search(rb'/_next/static/[^"\s]+\.(?:js|css)', index)
    assert asset, "root has no static JS/CSS reference"
    content = request(asset[0].decode())
    assert content and not content.lstrip().startswith(b"<"), "static asset missing or HTML"
    setup = json.loads(request("/api/setup/status"))
    assert setup["ready"] and not setup["llm"]["configured"]
    assert marker or setup["first_run"]
    assert not any(source["enabled"] for source in setup["sources"])
    settings = json.loads(request("/api/settings"))
    assert not any(settings["sources"].values())
    assert settings["auto_pipeline"] is False and settings["followed_keywords"] == marker
    logs = subprocess.check_output(["docker", "logs", volume], stderr=subprocess.STDOUT)
    assert b"postgresql+asyncpg://hireex:" not in logs and b"redis://:" not in logs
    print(f"- {tag} ready, UI, API and settings verified on `{volume}` · `{container['Image']}`")
    return container["Image"]


def install(tag, volume, refusal=None, **options):
    result = subprocess.run(
        ["sh", f"../{tag}.sh"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=dict(
            os.environ,
            HIREEX_CONTAINER=volume,
            HIREEX_VOLUME=volume,
            HIREEX_VERSION=tag,
            HIREEX_PORT=str(PORT),
            **options,
        ),
    )
    # The installer can emit startup logs on failure. Never upload or echo them.
    if refusal:
        assert result.returncode != 0 and refusal in result.stdout, f"expected refusal: {refusal}"
        print(f"- Refused {refusal}")
    else:
        assert result.returncode == 0 and "Hireex is running" in result.stdout, "install failed"


def uninstall(volume):
    docker("stop", "-t", "60", volume)
    assert docker("container", "inspect", "-f", "{{.State.ExitCode}}", volume) == "0"
    docker("rm", volume)
    docker("volume", "inspect", volume)
    print(f"- Stopped and removed container, retained `{volume}`")


def browser_job(saved_id=None):
    # Run from the empty consumer directory. Only these two harness scripts are checked out.
    if saved_id is None:
        assert json.loads(request("/api/jobs"))["total"] == 0, "expected a fresh workspace"
    script = Path(__file__).with_name("published_saved_job.cjs")
    job_id = subprocess.check_output(
        ["node", script, str(PORT), saved_id or "save"], text=True, timeout=180
    ).strip()
    assert str(UUID(job_id)) == job_id
    if saved_id is None:
        print(f"- Chromium imported one fictional CSV row, searched, saved and reloaded `{job_id}`")
    else:
        assert job_id == saved_id
        print("- Restart preserved Saved after reload · EN desktop, RU mobile, HE RTL mobile")
    return job_id


def verify_saved(headline, saved_id):
    profile = json.loads(request("/api/settings/profile"))
    assert profile["version"] == 1 and profile["profile"]["headline"] == headline
    (job,) = json.loads(request("/api/jobs?action=saved&archived=false"))["items"]
    assert job["id"] == saved_id and job["action"] == "saved" and job["archived"] is False
    print(f"- Synthetic profile and saved job `{saved_id}` verified")


def recover(tag, commit, volume, marker, arch, image_id, saved_id=None):
    # Tar the whole stopped volume, then compare the restored files before starting the app.
    copy = volume + "-restore"
    backup, archive = Path(f"../{volume}-data.tar"), Path(f"../{volume}-image.tar")
    helper = ["docker", "run", "--rm", "--pull=never", "--network=none", "--entrypoint=tar"]
    with backup.open("wb") as output:
        subprocess.run(
            [*helper, "-v", f"{volume}:/data:ro", image_id, "-C", "/data", "-cf", "-", "."],
            stdout=output,
            check=True,
        )
    checksum = sha256(backup)
    assert copy not in docker("volume", "ls", "-q").splitlines()
    docker("volume", "create", copy)
    for mode in ("-xpf", "-df"):
        with backup.open("rb") as source:
            subprocess.run(
                [*helper, "-i", "-v", f"{copy}:/data", image_id, "-C", "/data", mode, "-"],
                stdin=source,
                check=True,
                stdout=subprocess.DEVNULL,
            )
    assert sha256(backup) == checksum
    print(f"- Stopped /data backup restored and compared · `sha256:{checksum}`")

    # A unique loopback-only image name prevents falling back to a registry tag.
    local = f"127.0.0.1:1/{copy}"
    docker("tag", image_id, f"{local}:{tag}")
    docker("save", "-o", archive, f"{local}:{tag}")
    docker("image", "rm", f"{local}:{tag}")
    options = dict(HIREEX_REUSE_VOLUME="1", HIREEX_IMAGE=local, HIREEX_ARCHIVE=str(archive))
    install(tag, copy, "archive checksum mismatch", HIREEX_CHECKSUM="0" * 64, **options)
    options["HIREEX_CHECKSUM"] = sha256(archive)
    wrong = "arm64" if arch == "amd64" else "amd64"
    install(tag, copy, f"host needs linux/{wrong}", HIREEX_PLATFORM=wrong, **options)
    docker("image", "rm", f"{local}:{tag}")
    install(tag, copy, **options)
    assert verify(tag, commit, copy, marker) == image_id
    print(f"- Archive boot and restored setting verified · `sha256:{options['HIREEX_CHECKSUM']}`")
    if saved_id:
        verify_saved(marker[0], saved_id)
        print("- Restored API returned the same saved job")
    uninstall(copy)


def exercise(release, arch, *, check_job=False):
    tag, digest, _ = release
    commit = fetch(release, arch)
    volume = f"hireex-{uuid4().hex}"
    assert volume not in docker("volume", "ls", "-q").splitlines()
    assert volume not in docker("ps", "-a", "--format", "{{.Names}}").splitlines()
    marker = [f"synthetic-{volume}"]
    pinned = dict(HIREEX_IMAGE_DIGEST=digest)
    install(tag, volume, **pinned)
    (image,) = json.loads(docker("image", "inspect", f"{IMAGE}@{digest}"))
    assert image["Os"] == "linux" and image["Architecture"] == arch
    image_id = verify(tag, commit, volume, [])
    assert image_id == image["Id"]
    install(tag, volume, f"container named {volume} already exists", **pinned)
    saved_id = browser_job() if check_job else None
    request("/api/settings", {"followed_keywords": marker})
    if saved_id:
        request("/api/settings/profile", {"headline": marker[0], "expected_version": 0})
        verify_saved(marker[0], saved_id)
    docker("restart", "-t", "60", volume)
    assert verify(tag, commit, volume, marker) == image_id
    print("- Restart kept the synthetic setting")
    if saved_id:
        verify_saved(marker[0], saved_id)
        browser_job(saved_id)
    uninstall(volume)
    install(tag, volume, f"volume named {volume} already exists", **pinned)
    recover(tag, commit, volume, marker, arch, image_id, saved_id)
    return commit, image_id, volume, marker, saved_id


def main():
    if not __debug__ or os.environ.get("RUNNER_KIND") != "github-hosted":
        raise SystemExit("Use the published-consumer workflow on a disposable GitHub-hosted runner")
    arch = os.environ["ARCH"]
    assert platform.machine() == {"amd64": "x86_64", "arm64": "aarch64"}[arch]
    current, previous = pins(), pins("PREVIOUS_")
    print(f"Workflow `{os.environ['GITHUB_SHA']}` · linux/{arch}\n")
    if previous:
        old, new = (tuple(map(int, release[0][1:].split("."))) for release in (previous, current))
        assert old < new, "previous tag must be older"
        assert previous[1] != current[1]

    with tempfile.TemporaryDirectory(prefix="hireex-consumer-") as root:
        # Keep the runner's home unchanged; credentials and client config are isolated.
        for key in list(os.environ):
            if key not in {"PATH", "HOME"}:
                del os.environ[key]
        docker_config = Path(root) / ".docker"
        docker_config.mkdir(mode=0o700)
        os.environ.update(
            DOCKER_CONFIG=str(docker_config),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            GIT_TERMINAL_PROMPT="0",
        )
        os.chdir(root)
        Path("consumer").mkdir()
        os.chdir("consumer")
        assert IMAGE not in docker("image", "ls", "--format", "{{.Repository}}").splitlines()
        target, expected, _, _, _ = exercise(current, arch, check_job=True)
        if previous:
            # Keep older upgrade rehearsals compatible with their original UI.
            _, _, volume, marker, saved_id = exercise(previous, arch, check_job=old >= (0, 7, 0))
            recovery = [Path(f"../{volume}-{kind}.tar") for kind in ("data", "image")]
            recovery_checksums = [sha256(path) for path in recovery]
            install(current[0], volume, HIREEX_REUSE_VOLUME="1", HIREEX_IMAGE_DIGEST=current[1])
            assert verify(current[0], target, volume, marker) == expected
            if saved_id:
                verify_saved(marker[0], saved_id)
                docker("restart", "-t", "60", volume)
                assert verify(current[0], target, volume, marker) == expected
                verify_saved(marker[0], saved_id)
                browser_job(saved_id)
                print(f"- Upgrade and restart kept the profile and saved job `{saved_id}`")
            uninstall(volume)
            assert [sha256(path) for path in recovery] == recovery_checksums
            print("- The rehearsed pre-upgrade data and image archives remain unchanged")
            print(
                f"- Same-volume upgrade {previous[0]} → {current[0]} retained the earlier setting"
            )
        else:
            print("- No cross-version upgrade requested")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pins-file", help="Reviewed release inputs, used by PR and main checks")
    arguments = parser.parse_args()
    if arguments.pins_file:
        os.environ.update(read_pins_file(arguments.pins_file))
    main()
