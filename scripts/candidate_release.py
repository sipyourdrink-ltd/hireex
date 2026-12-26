"""Rehearse the source Lite candidate on a disposable native image-workflow runner."""

import http.client
import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path
from uuid import uuid4

from scripts.published_consumer import (
    IMAGE,
    PORT,
    docker,
    install,
    request,
    sha256,
    uninstall,
    verify,
)

# Last independently exercised release. Update all three pins when advancing the baseline.
PREVIOUS = "v0.6.0"
PREVIOUS_SHA = "f467d01be808b21847ace7eb461fd37e5ac17ed2"
INDEX = "sha256:a937443f0e9bc68bbd9c181ace84e25465fd09760c638b1b44840034e89bbef9"


def archive(ref, tag, name, arch):
    (image,) = json.loads(docker("image", "inspect", ref))
    assert image["Os"] == "linux" and image["Architecture"] == arch
    # A unique loopback-only repository makes accidental registry fallback fail.
    local = f"127.0.0.1:1/{name}"
    alias = f"{local}:{tag}"
    path = Path(f"{name}.tar")
    docker("tag", image["Id"], alias)
    docker("save", "-o", path, alias)
    docker("image", "rm", alias)
    checksum = sha256(path)
    print(f"- {tag} · {ref} · `{image['Id']}` · archive `sha256:{checksum}`")
    return image["Id"], dict(HIREEX_IMAGE=local, HIREEX_ARCHIVE=str(path), HIREEX_CHECKSUM=checksum)


def check_logs(cid):
    # The entrypoint generates 32-byte hex secrets. Keep logs out of CI output.
    logs = subprocess.check_output(["docker", "logs", cid], stderr=subprocess.STDOUT)
    assert not re.search(rb"(?i)(postgres(ql)?(\+asyncpg)?|rediss?)://|\b[\da-f]{64}\b", logs)


def restricted_install(tag, volume, candidate):
    # Keep the host's published port and Docker Unix socket reachable. The IP
    # filter applies to the installer and its children, not the Docker daemon.
    alias = f"{candidate['HIREEX_IMAGE']}:{tag}"
    tags = docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}}").splitlines()
    assert alias not in tags, "the archive tag must be absent before installation"
    uid = os.getuid()
    assert uid != 0, "the archive installer must run as the unprivileged runner"
    options = dict(
        {key: os.environ[key] for key in ("PATH", "HOME", "DOCKER_CONFIG", "CURL_HOME")},
        HIREEX_CONTAINER=volume,
        HIREEX_VOLUME=volume,
        HIREEX_VERSION=tag,
        HIREEX_PORT=str(PORT),
        **candidate,
    )
    # Unsupported cgroup filtering may be ignored. Check a real listener on
    # another local address before exec, in the same service as the installer.
    probe = """
import os, socket, sys
if os.geteuid() != int(sys.argv[1]):
    sys.exit(1)
try:
    socket.create_connection(("127.0.0.2", int(sys.argv[2])), timeout=3).close()
except (TimeoutError, PermissionError):
    print("restricted installer control passed", flush=True)
else:
    sys.exit(1)
os.execv("/bin/sh", ["sh", sys.argv[3]])
"""
    with socket.socket() as control:
        control.bind(("127.0.0.2", 0))
        control.listen()
        address = control.getsockname()
        socket.create_connection(address, timeout=3).close()
        launcher = ["/usr/bin/sudo", "-n", "/usr/bin/systemd-run"]
        service = ["--quiet", "--pipe", "--wait", "--collect"]
        properties = [
            "--property=RuntimeMaxSec=480",
            "--property=NoNewPrivileges=yes",
            "--property=IPAddressDeny=any",
            "--property=IPAddressAllow=127.0.0.1/32",
        ]
        command = [
            *launcher,
            *service,
            *properties,
            f"--uid={uid}",
            f"--gid={os.getgid()}",
            f"--working-directory={Path.cwd()}",
            "/usr/bin/env",
            "-i",
            *(f"{key}={value}" for key, value in options.items()),
            "/usr/bin/python3",
            "-I",
            "-c",
            probe,
            str(uid),
            str(address[1]),
            f"../{tag}.sh",
        ]
        try:
            result = subprocess.run(
                command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=510
            )
        except (OSError, subprocess.TimeoutExpired):
            raise RuntimeError("restricted installer service unavailable or timed out") from None
    # The installer can emit container logs on failure. Never echo its output.
    if "restricted installer control passed" not in result.stdout.splitlines():
        raise RuntimeError("installer IP restriction unavailable or negative control failed")
    if result.returncode or f"Open http://localhost:{PORT}" not in result.stdout:
        raise RuntimeError(
            "archive installation failed under the verified installer IP restriction"
        )
    print("- Installer reached the published port with only 127.0.0.1 allowed. Control denied.")


def loopback(cid, path, *options):
    return docker(
        "exec",
        cid,
        "curl",
        "-q",
        "-fs",
        "--noproxy",
        "*",
        "--max-time",
        "10",
        *options,
        "http://127.0.0.1:8080" + path,
    )


def check_boot(cid, tag, commit):
    health = json.loads(
        loopback(
            cid,
            "/api/healthz",
            "--retry",
            "180",
            "--retry-connrefused",
            "--retry-delay",
            "1",
            "--retry-max-time",
            "200",
        )
    )
    assert health["build"] == {"version": tag[1:], "sha": commit}
    assert health["ready"] is True
    assert all(health["checks"][key] is True for key in ("migrations", "database", "static"))
    assert "Hireex" in loopback(cid, "/")
    assert json.loads(loopback(cid, "/api/setup/status"))["first_run"] is True


def isolated_boot(alias, image_id, tag, commit):
    # Exercise the image reloaded by install.sh, with its own anonymous /data.
    # No host port or network device beyond loopback. This proves readiness
    # without egress, not the absence of unsuccessful connection attempts.
    cid = docker("run", "--rm", "-d", "--network=none", "--pull=never", alias)
    try:
        (info,) = json.loads(docker("container", "inspect", cid))
        assert info["Image"] == image_id and info["HostConfig"]["NetworkMode"] == "none"
        assert docker("exec", cid, "ls", "/sys/class/net") == "lo"
        check_boot(cid, tag, commit)
        check_logs(cid)
        print("- Archive boot with network none · only lo · UI and setup · startup log check")
        print("- /api/healthz · ready, migrations, database and static all true · build matched")
    finally:
        docker("stop", "-t", "60", cid)


def bridge_counters(cid):
    # A loopback resolver (including Docker's embedded DNS) could forward
    # lookups outside the namespace without incrementing its eth0 counters.
    assert set(docker("exec", cid, "ls", "/sys/class/net").split()) == {"lo", "eth0"}
    routes = docker("exec", cid, "cat", "/proc/net/route").splitlines()
    assert any(
        row[0] == "eth0"
        and row[1] == row[7] == "00000000"
        and int(row[2], 16) != 0
        and int(row[3], 16) & 3 == 3
        for row in map(str.split, routes[1:])
        if len(row) >= 8
    ), "expected a default route through the bridge gateway"
    config = docker("exec", cid, "cat", "/etc/resolv.conf").splitlines()
    try:
        servers = [
            ipaddress.ip_address(row[1])
            for row in map(str.split, config)
            if row and row[0] == "nameserver"
        ]
    except (IndexError, ValueError):
        raise AssertionError("invalid bridge resolver configuration") from None
    assert any(ip.version == 4 for ip in servers), "expected an IPv4 resolver for the default route"
    for ip in servers:
        if ip.version == 6:
            ip = ip.ipv4_mapped or ip
        assert not (ip.is_loopback or ip.is_unspecified or ip.is_multicast), "invalid resolver"
    paths = [f"/sys/class/net/{dev}/statistics/tx_packets" for dev in ("eth0", "lo")]
    eth, lo = map(int, docker("exec", cid, "cat", *paths).split())
    assert eth >= 0 and lo >= 0
    return eth, lo


def startup_traffic(alias, image_id, tag, commit):
    # Establish the bridge before sampling. No published ports or external
    # probes. Observe packet counters only, not payloads or failed syscalls.
    run = ["run", "--rm", "-d", "--pull=never"]
    holder = docker(
        *run, "--network=bridge", "--no-healthcheck", "--entrypoint=sleep", image_id, "300"
    )
    try:
        time.sleep(3)  # Let Docker finish announcing the interface before the baseline.
        eth, lo = bridge_counters(holder)
        network = f"container:{holder}"
        cid = docker(*run, f"--network={network}", alias)
        try:
            (info,) = json.loads(docker("container", "inspect", cid))
            assert info["Image"] == image_id and info["HostConfig"]["NetworkMode"] == network
            assert not info["HostConfig"]["PortBindings"]
            check_boot(cid, tag, commit)
            settings = json.loads(loopback(cid, "/api/settings"))
            assert settings["auto_pipeline"] is False
            assert settings["sources"] and all(v is False for v in settings["sources"].values())
            assert json.loads(loopback(cid, "/api/llm/settings"))["provider"] == "none"
            assert json.loads(loopback(cid, "/api/settings/pack-subscription")) is None
            time.sleep(3)  # Include the first background ticks after readiness.
            assert json.loads(loopback(cid, "/api/healthz"))["ready"] is True
            after_eth, after_lo = bridge_counters(cid)
            assert after_lo > lo, "loopback traffic control failed"
            assert after_eth == eth, f"bridge TX changed during fresh startup: {eth} -> {after_eth}"
        finally:
            docker("stop", "-t", "60", cid)
    finally:
        docker("stop", "-t", "1", holder)
    print(
        f"- Fresh bridge boot through readiness + 3s · eth0 TX {eth} → {after_eth} packets"
        f" · lo TX {lo} → {after_lo} · sources, Auto, model and subscription off"
    )


def post(path, **body):
    connection = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    try:
        connection.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = connection.getresponse()
        assert response.status == 200, f"{path} HTTP {response.status}"
        return json.load(response)
    finally:
        connection.close()


def seed(volume):
    request("/api/settings", {"followed_keywords": [volume]})
    request("/api/settings/profile", {"headline": volume, "expected_version": 0})
    result = post(
        "/api/ingest/airtable-csv",
        csv="5/12/2026,Engineering,Synthetic Engineer,Example,Tools,https://jobs.example/test/",
    )
    assert result["accepted"] == 1 and result["requests_made"] == 0 and not result["failures"]
    (job,) = json.loads(request("/api/jobs"))["items"]
    saved = post("/api/jobs/actions", action="saved", selection={"kind": "ids", "ids": [job["id"]]})
    assert saved["affected"] == 1
    return job["id"]


def verify_data(volume, job_id):
    profile = json.loads(request("/api/settings/profile"))
    assert profile["version"] == 1 and profile["profile"]["headline"] == volume
    (job,) = json.loads(request("/api/jobs?action=saved&archived=false"))["items"]
    assert job["id"] == job_id and job["action"] == "saved" and job["archived"] is False
    print(f"- Synthetic profile and saved job `{job_id}` verified")


def snapshot(volume, image_id, mode):
    # The source and restore volumes are always stopped. Never overwrite the
    # upgraded data. The full archive includes private files and stays on-runner.
    writing = mode == "-cf"
    mount = f"{volume}:/data" + ("" if mode == "-xpf" else ":ro")
    helper = ["docker", "run", "--rm", "-i", "--pull=never", "--network=none", "--entrypoint=tar"]
    with Path("data.tar").open("wb" if writing else "rb") as stream:
        subprocess.run(
            [*helper, "-v", mount, image_id, "-C", "/data", mode, "-", "."],
            stdin=subprocess.DEVNULL if writing else stream,
            stdout=stream if writing else subprocess.DEVNULL,
            check=True,
        )


def exercise(tag, commit, arch):
    root = f"hireex-{uuid4().hex}"
    fresh, old, restored = root + "-fresh", root + "-old", root + "-restore"
    names = {fresh, old, restored}
    assert names.isdisjoint(docker("volume", "ls", "-q").splitlines())
    assert names.isdisjoint(docker("ps", "-a", "--format", "{{.Names}}").splitlines())
    baseline = f"{IMAGE}@{INDEX}"
    docker("pull", "--platform", f"linux/{arch}", baseline)
    previous_id, previous = archive(baseline, PREVIOUS, old, arch)
    image_id, candidate = archive(f"hireex:ci-{arch}", tag, fresh, arch)
    assert image_id != previous_id
    alias = f"{candidate['HIREEX_IMAGE']}:{tag}"
    bad = dict(candidate, HIREEX_CHECKSUM="0" * 64)
    install(tag, fresh, "archive checksum mismatch", **bad)
    assert alias not in docker("image", "ls", "--format", "{{.Repository}}:{{.Tag}}").splitlines()
    wrong = "arm64" if arch == "amd64" else "amd64"
    install(tag, fresh, f"host needs linux/{wrong}", HIREEX_PLATFORM=wrong, **candidate)
    docker("image", "rm", alias)
    restricted_install(tag, fresh, candidate)
    assert verify(tag, commit, fresh, []) == image_id
    install(tag, fresh, f"container named {fresh} already exists", **candidate)
    request("/api/settings", {"followed_keywords": [fresh]})
    docker("restart", "-t", "60", fresh)
    assert verify(tag, commit, fresh, [fresh]) == image_id
    check_logs(fresh)
    print("- Fresh candidate restart retained the synthetic setting")
    uninstall(fresh)
    install(tag, fresh, f"volume named {fresh} already exists", **candidate)
    isolated_boot(alias, image_id, tag, commit)
    startup_traffic(alias, image_id, tag, commit)

    install(PREVIOUS, old, **previous)
    assert verify(PREVIOUS, PREVIOUS_SHA, old, []) == previous_id
    job_id = seed(old)
    assert json.loads(request("/api/settings"))["followed_keywords"] == [old]
    verify_data(old, job_id)
    uninstall(old)
    snapshot(old, previous_id, "-cf")
    backup = sha256(Path("data.tar"))
    snapshot(old, previous_id, "-df")
    print(f"- Stopped {PREVIOUS} /data compared · `sha256:{backup}`")

    docker("image", "rm", alias)
    install(tag, old, HIREEX_REUSE_VOLUME="1", **candidate)
    assert verify(tag, commit, old, [old]) == image_id
    check_logs(old)
    verify_data(old, job_id)
    if tag == PREVIOUS:
        print(
            f"- {tag} same-volume replacement verified. Cross-version check pending version bump."
        )
    else:
        print(f"- {PREVIOUS} → {tag} same-volume upgrade verified")
    request("/api/settings", {"followed_keywords": [fresh]})
    assert json.loads(request("/api/settings"))["followed_keywords"] == [fresh]
    uninstall(old)

    assert sha256(Path("data.tar")) == backup
    docker("volume", "create", "--label", f"ai.hireex.candidate={root}", restored)
    owner = '{{index .Labels "ai.hireex.candidate"}}'
    assert docker("volume", "inspect", "-f", owner, restored) == root
    snapshot(restored, previous_id, "-xpf")
    snapshot(restored, previous_id, "-df")
    docker("image", "rm", f"{previous['HIREEX_IMAGE']}:{PREVIOUS}")
    install(PREVIOUS, restored, HIREEX_REUSE_VOLUME="1", **previous)
    assert verify(PREVIOUS, PREVIOUS_SHA, restored, [old]) == previous_id
    verify_data(old, job_id)
    uninstall(restored)
    print(f"- {PREVIOUS} rollback verified on a separate restore. Upgraded volume retained.")


def main():
    if (
        not __debug__
        or os.environ.get("RUNNER_KIND") != "github-hosted"
        or os.environ.get("GITHUB_ACTIONS") != "true"
    ):
        raise SystemExit("Use the image workflow on a disposable GitHub-hosted runner")
    arch, commit = os.environ["ARCH"], os.environ["GITHUB_SHA"]
    assert platform.machine() == {"amd64": "x86_64", "arm64": "aarch64"}[arch]
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == commit
    tag = "v" + tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
    assert re.fullmatch(r"v\d+\.\d+\.\d+(rc\d+)?", tag)
    print(f"### {tag} · linux/{arch} · source `{commit}`\n")
    print(f"- Source installer `{sha256(Path('install.sh'))}` · baseline source `{PREVIOUS_SHA}`")
    with tempfile.TemporaryDirectory(prefix="hireex-candidate-") as root:
        # Use the checkout's installer for both archive paths, never a tag URL.
        for version in {tag, PREVIOUS}:
            shutil.copyfile("install.sh", Path(root) / f"{version}.sh")
        for key in list(os.environ):
            if key not in {"PATH", "HOME"}:
                del os.environ[key]
        config = Path(root) / ".docker"
        config.mkdir(mode=0o700)
        os.environ.update(DOCKER_CONFIG=str(config), CURL_HOME=root)
        work = Path(root) / "consumer"
        work.mkdir()
        os.chdir(work)
        exercise(tag, commit, arch)


if __name__ == "__main__":
    main()
