"""Deployment contract for the production and isolated demo compositions.

These tests never talk to Docker or a host. They pin the properties a real
deployment must have before it is allowed to run: authenticated/SMTP production
settings, an isolated synthetic demo with its own data and seed path, loopback
internal ports, digest-pinned images, a retained previous release for rollback,
and a wrapper that does nothing without an explicit ``--apply``.
"""

from __future__ import annotations

import importlib.util
import json
import re
import stat
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy"
SCRIPT = ROOT / "scripts" / "deploy_hireex.py"
DIGEST = "sha256:" + "a" * 64
CADDY_DIGEST = "sha256:" + "b" * 64
NEXT_DIGEST = "sha256:" + "c" * 64
JWT_SECRET = "contract-jwt-secret-" + "x" * 32


def _module() -> Any:
    assert SCRIPT.is_file(), "scripts/deploy_hireex.py must exist"
    spec = importlib.util.spec_from_file_location("deploy_hireex_contract", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _production_env() -> dict[str, str]:
    return {
        "HIREEX_IMAGE": f"ghcr.io/example/hireex@{DIGEST}",
        "HIREEX_CADDY_IMAGE": f"caddy@{CADDY_DIGEST}",
        "HIREEX_DOMAIN": "app.example.test",
        "HIREEX_ALLOWED_HOSTS": "app.example.test",
        "HIREEX_TLS_EMAIL": "ops@example.test",
        "HIREEX_JWT_SECRET": JWT_SECRET,
        "HIREEX_ALLOW_REMOTE": "true",
        "HIREEX_LOCAL_SINGLE_USER": "false",
        "HIREEX_SMTP_URL": "smtps://mail.example.test:465",
        "HIREEX_SMTP_FROM": "hireex@example.test",
    }


def _demo_env(tmp_path: Path) -> dict[str, str]:
    seed = tmp_path / "seed"
    seed.mkdir()
    (seed / "jobs.json").write_text("[]", encoding="utf-8")
    return {
        "HIREEX_IMAGE": f"ghcr.io/example/hireex@{DIGEST}",
        "HIREEX_CADDY_IMAGE": f"caddy@{CADDY_DIGEST}",
        "HIREEX_DOMAIN": "demo.example.test",
        "HIREEX_ALLOWED_HOSTS": "demo.example.test",
        "HIREEX_TLS_EMAIL": "ops@example.test",
        "HIREEX_JWT_SECRET": JWT_SECRET,
        "HIREEX_ALLOW_REMOTE": "true",
        "HIREEX_LOCAL_SINGLE_USER": "false",
        "HIREEX_DEMO_MODE": "true",
        "HIREEX_DEMO_SEED_DIR": str(seed),
    }


def _write_env(path: Path, env: dict[str, str]) -> Path:
    path.write_text(
        "".join(f"{key}={value}\n" for key, value in env.items()), encoding="utf-8"
    )
    path.chmod(0o600)
    return path


def _compose(path: Path) -> dict[str, Any]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_legacy_api_producer_and_source_build_use_the_api_target() -> None:
    workflow = _compose(ROOT / ".github/workflows/docker.yml")
    build = next(
        step["with"]
        for step in workflow["jobs"]["api"]["steps"]
        if step.get("uses", "").startswith("docker/build-push-action@")
    )
    assert build["file"] == "Dockerfile"
    assert build.get("target") == "api"

    services = _compose(ROOT / "docker-compose.yml")["services"]
    for name in ("api", "api-worker"):
        assert services[name]["build"].get("target") == "api"


def test_api_target_uses_external_services_and_lite_stays_the_default() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    stages = re.findall(
        r"^FROM [^\n]+ AS ([\w-]+)\n(.*?)(?=^FROM |\Z)",
        dockerfile,
        re.MULTILINE | re.DOTALL,
    )
    assert stages[-1][0] == "runtime"
    api = dict(stages)["api"]
    assert "COPY api ./api" in api
    assert "COPY core ./core" in api
    assert "EXPOSE 8000" in api
    assert 'CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]' in api
    assert not re.search(r"^ENTRYPOINT ", api, re.MULTILINE)
    assert "/usr/local/bin/hireex-entrypoint" in dict(stages)["runtime"]


def test_legacy_public_compose_supplies_the_api_database_setting() -> None:
    env = _compose(ROOT / "compose.public.yml")["services"]["api"]["environment"]
    assert env["HIREEX_DATABASE__URL"] == env["DATABASE_URL"]


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str | None]] = []

    def run(self, command: list[str], *, env: dict[str, str], cwd: Path | None = None,
            timeout: int = 600) -> str:
        self.calls.append((list(command), env.get("HIREEX_IMAGE")))
        return ""

    def subcommands(self) -> list[str]:
        verbs = []
        for command, _ in self.calls:
            verbs.append(next((token for token in command if token in {"pull", "up"}), ""))
        return verbs

    def images(self) -> list[str | None]:
        return [call[1] for call in self.calls]


def test_production_requires_auth_smtp_and_secrets() -> None:
    module = _module()
    env = _production_env()
    module.validate("production", env)

    for key in (
        "HIREEX_ALLOW_REMOTE",
        "HIREEX_LOCAL_SINGLE_USER",
        "HIREEX_JWT_SECRET",
        "HIREEX_SMTP_URL",
        "HIREEX_SMTP_FROM",
        "HIREEX_DOMAIN",
    ):
        broken = dict(env)
        broken.pop(key)
        with pytest.raises(module.DeployError, match=key):
            module.validate("production", broken)

    with pytest.raises(module.DeployError, match="HIREEX_JWT_SECRET"):
        module.validate("production", {**env, "HIREEX_JWT_SECRET": "short"})
    with pytest.raises(module.DeployError, match="HIREEX_SMTP_URL"):
        module.validate("production", {**env, "HIREEX_SMTP_URL": "https://mail.example.test"})
    with pytest.raises(module.DeployError, match="HIREEX_ALLOW_REMOTE"):
        module.validate("production", {**env, "HIREEX_ALLOW_REMOTE": "false"})
    with pytest.raises(module.DeployError, match="HIREEX_LOCAL_SINGLE_USER"):
        module.validate("production", {**env, "HIREEX_LOCAL_SINGLE_USER": "true"})
    with pytest.raises(module.DeployError, match="digest"):
        module.validate("production", {**env, "HIREEX_IMAGE": "ghcr.io/example/hireex:latest"})
    with pytest.raises(module.DeployError, match="HIREEX_ALLOWED_HOSTS"):
        module.validate("production", {**env, "HIREEX_ALLOWED_HOSTS": "other.example.test"})
    with pytest.raises(module.DeployError, match="demo"):
        module.validate(
            "production",
            {
                **env,
                "HIREEX_DOMAIN": "demo.example.test",
                "HIREEX_ALLOWED_HOSTS": "demo.example.test",
            },
        )


def test_demo_refuses_provider_billing_and_uses_its_own_seed(tmp_path: Path) -> None:
    module = _module()
    env = _demo_env(tmp_path)
    release = module.validate("demo", env)
    assert release.seed_dir == Path(env["HIREEX_DEMO_SEED_DIR"])
    assert release.compose_file == DEPLOY / "demo.yml"

    for key in (
        "HIREEX_SMTP_URL",
        "LEMONSQUEEZY_API_KEY",
        "STRIPE_SECRET_KEY",
        "OPENAI_API_KEY",
        "HIREEX_BILLING_ENABLED",
    ):
        with pytest.raises(module.DeployError, match="demo"):
            module.validate("demo", {**env, key: "value"})

    with pytest.raises(module.DeployError, match="HIREEX_DEMO_MODE"):
        module.validate("demo", {**env, "HIREEX_DEMO_MODE": "false"})
    with pytest.raises(module.DeployError, match="seed"):
        module.validate("demo", {**env, "HIREEX_DEMO_SEED_DIR": str(tmp_path / "missing")})
    with pytest.raises(module.DeployError, match="demo"):
        module.validate(
            "demo",
            {
                **env,
                "HIREEX_DOMAIN": "app.example.test",
                "HIREEX_ALLOWED_HOSTS": "app.example.test",
            },
        )


def test_dry_run_plans_without_executing_and_apply_requires_the_flag(tmp_path: Path) -> None:
    module = _module()
    env = _production_env()
    recorder = _Recorder()

    result = module.deploy(
        "production",
        env,
        state_dir=tmp_path / "state",
        apply=False,
        run=recorder.run,
        verify=lambda url: True,
        ops_preflight=lambda: {"path": "unused"},
    )
    assert recorder.calls == []
    assert result.dry_run is True
    assert result.applied is False
    assert any("pull" in command for command in result.commands)
    assert any("up" in command and "--wait" in command for command in result.commands)
    assert str(tmp_path / "state") not in " ".join(map(str, result.commands))

    env_file = _write_env(tmp_path / "production.env", env)
    rc = module.main(
        [
            "--mode",
            "production",
            "--env-file",
            str(env_file),
            "--state-dir",
            str(tmp_path / "state"),
        ]
    )
    assert rc == 0
    assert not (tmp_path / "state").exists()


@pytest.mark.parametrize("mode", ["production", "demo"])
@pytest.mark.parametrize("interrupted", [False, True], ids=["http-failure", "up-timeout"])
def test_failed_upgrade_never_starts_an_old_image_on_changed_data(
    tmp_path: Path, mode: str, interrupted: bool
) -> None:
    module = _module()
    state_dir = tmp_path / "state"
    state_file = state_dir / f"{mode}.json"
    recorder = _Recorder()
    first = _production_env() if mode == "production" else _demo_env(tmp_path)

    module.deploy(
        mode,
        first,
        state_dir=state_dir,
        apply=True,
        run=recorder.run,
        verify=lambda url: True,
        ops_preflight=lambda: {"path": "preflight"},
    )
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["current_image"] == first["HIREEX_IMAGE"]
    assert state["previous_image"] is None

    subcommands = recorder.subcommands()
    assert subcommands.index("pull") < subcommands.index("up")
    up_command = recorder.calls[subcommands.index("up")][0]
    assert "--wait" in up_command

    second = {**first, "HIREEX_IMAGE": f"ghcr.io/example/hireex@{NEXT_DIGEST}"}
    module.deploy(
        mode,
        second,
        state_dir=state_dir,
        apply=True,
        run=recorder.run,
        verify=lambda url: True,
        ops_preflight=lambda: {"path": "preflight"},
    )
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert state["current_image"] == second["HIREEX_IMAGE"]
    assert state["previous_image"] == first["HIREEX_IMAGE"]

    failing = _Recorder()
    third = {**first, "HIREEX_IMAGE": f"ghcr.io/example/hireex@sha256:{'d' * 64}"}

    def run(command: list[str], *, env: dict[str, str]) -> str:
        failing.run(command, env=env)
        on_disk = json.loads(state_file.read_text())
        if "pull" in command:
            assert on_disk == state
        else:
            # Once up runs, the candidate can write data even if Compose times out.
            assert on_disk["pending_upgrade"] == third["HIREEX_IMAGE"]
            if interrupted:
                raise subprocess.TimeoutExpired(command, timeout=600)
        return ""

    error = subprocess.TimeoutExpired if interrupted else module.DeployError
    with pytest.raises(error) as failure:
        module.deploy(
            mode,
            third,
            state_dir=state_dir,
            apply=True,
            run=run,
            verify=lambda url: False,
            ops_preflight=lambda: {"path": "third-preflight"},
        )
    assert failing.subcommands() == ["pull", "up"]
    assert failing.images() == [third["HIREEX_IMAGE"]] * 2
    failed = json.loads(state_file.read_text(encoding="utf-8"))
    for key in ("current_image", "previous_image", "history"):
        assert failed[key] == state[key]
    assert failed["pending_upgrade"] == third["HIREEX_IMAGE"]
    if not interrupted:
        assert "traffic" in str(failure.value) and "compatible" in str(failure.value)
        assert "never switched" not in str(failure.value)
        assert failed["last_failed_image"] == third["HIREEX_IMAGE"]
        assert failed["ops_preflight"] == {"path": "third-preflight"}
    assert stat.S_IMODE(state_file.stat().st_mode) == 0o600
    assert JWT_SECRET not in state_file.read_text() + str(failure.value)

    # The operator restores compatible data first (R8). Only an explicit
    # rollback may start the last verified image, never the older first one.
    recovery = _Recorder()
    module.deploy(
        mode,
        second,
        state_dir=state_dir,
        apply=True,
        rollback=True,
        run=recovery.run,
        verify=lambda url: True,
        ops_preflight=lambda: {"path": "recovery-preflight"},
    )
    assert recovery.images() == [second["HIREEX_IMAGE"]] * 2
    restored = json.loads(state_file.read_text())
    assert restored["current_image"] == second["HIREEX_IMAGE"]
    assert restored["rolled_back_from"] == third["HIREEX_IMAGE"]
    assert restored["ops_preflight"] == {"path": "recovery-preflight"}
    assert "pending_upgrade" not in restored


def test_preflight_or_pull_failure_keeps_state_and_failed_marker_write_blocks_up(
    tmp_path: Path,
) -> None:
    module = _module()
    env = _demo_env(tmp_path)
    recorder = _Recorder()
    state_dir = tmp_path / "state"

    def reject() -> dict[str, str]:
        raise module.DeployError("preflight refused")

    def fail_pull(command: list[str], *, env: dict[str, str]) -> str:
        recorder.run(command, env=env)
        raise module.DeployError("pull failed")

    with pytest.raises(module.DeployError, match="preflight refused"):
        module.deploy(
            "demo", env, state_dir=state_dir, apply=True, run=recorder.run, ops_preflight=reject,
        )
    assert recorder.calls == [] and not state_dir.exists()
    with pytest.raises(module.DeployError, match="pull failed"):
        module.deploy(
            "demo", env, state_dir=state_dir, apply=True, run=fail_pull,
            ops_preflight=lambda: {"path": "preflight"},
        )
    assert recorder.subcommands() == ["pull"] and not state_dir.exists()
    state_dir.write_text("occupied")
    with pytest.raises(module.DeployError, match="pending upgrade"):
        module.deploy(
            "demo", env, state_dir=state_dir, apply=True, run=recorder.run,
            verify=lambda url: True, ops_preflight=lambda: {"path": "preflight"},
        )
    assert recorder.subcommands() == ["pull", "pull"]
    assert state_dir.read_text() == "occupied"


def test_failed_first_apply_records_attempt_without_inventing_a_rollback(tmp_path: Path) -> None:
    module = _module()
    env = _demo_env(tmp_path)
    recorder = _Recorder()
    with pytest.raises(module.DeployError, match="health check failed"):
        module.deploy(
            "demo", env, state_dir=tmp_path, apply=True, run=recorder.run,
            verify=lambda url: False, ops_preflight=lambda: {"path": "preflight"},
        )
    state = json.loads((tmp_path / "demo.json").read_text())
    assert state["last_failed_image"] == env["HIREEX_IMAGE"]
    assert not state.get("current_image") and not state.get("history")
    with pytest.raises(module.DeployError, match="previous"):
        module.deploy("demo", env, state_dir=tmp_path, apply=True, rollback=True, run=recorder.run)
    assert recorder.subcommands() == ["pull", "up"]


def test_rollback_refuses_an_unpinned_record_before_running_compose(tmp_path: Path) -> None:
    module = _module()
    recorder = _Recorder()
    (tmp_path / "production.json").write_text(json.dumps({"previous_image": "example:latest"}))
    with pytest.raises(module.DeployError, match="digest"):
        module.deploy(
            "production", _production_env(), state_dir=tmp_path, apply=True, rollback=True,
            run=recorder.run, verify=lambda url: True, ops_preflight=lambda: {"path": "preflight"},
        )
    assert recorder.calls == []


def test_explicit_rollback_uses_the_previous_digest(tmp_path: Path) -> None:
    module = _module()
    state_dir = tmp_path / "state"
    recorder = _Recorder()
    first = _production_env()
    second = {**first, "HIREEX_IMAGE": f"ghcr.io/example/hireex@{NEXT_DIGEST}"}

    for env in (first, second):
        module.deploy(
            "production",
            env,
            state_dir=state_dir,
            apply=True,
            run=recorder.run,
            verify=lambda url: True,
            ops_preflight=lambda: {"path": "preflight"},
        )

    failed_rollback = _Recorder()
    with pytest.raises(module.DeployError, match="compatible"):
        module.deploy(
            "production", second, state_dir=state_dir, apply=True, rollback=True,
            run=failed_rollback.run, verify=lambda url: False,
            ops_preflight=lambda: {"path": "preflight"},
        )
    assert failed_rollback.images() == [first["HIREEX_IMAGE"]] * 2
    failed = json.loads((state_dir / "production.json").read_text())
    assert failed["last_failed_image"] == first["HIREEX_IMAGE"]
    assert failed["current_image"] == second["HIREEX_IMAGE"]
    assert "pending_upgrade" not in failed

    rollback = _Recorder()
    result = module.deploy(
        "production",
        second,
        state_dir=state_dir,
        apply=True,
        rollback=True,
        run=rollback.run,
        verify=lambda url: True,
        ops_preflight=lambda: {"path": "preflight"},
    )
    assert result.applied is True
    assert rollback.images() == [first["HIREEX_IMAGE"]] * 2
    state = json.loads((state_dir / "production.json").read_text(encoding="utf-8"))
    assert state["current_image"] == first["HIREEX_IMAGE"]

    with pytest.raises(module.DeployError, match="previous"):
        module.deploy(
            "production",
            second,
            state_dir=state_dir,
            apply=True,
            rollback=True,
            run=rollback.run,
            verify=lambda url: True,
            ops_preflight=lambda: {"path": "preflight"},
        )


def test_env_files_must_not_be_group_or_world_readable(tmp_path: Path) -> None:
    module = _module()
    env_file = _write_env(tmp_path / "production.env", _production_env())
    assert module.load_env_file(env_file)["HIREEX_IMAGE"].endswith(DIGEST)

    env_file.chmod(0o644)
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o644
    with pytest.raises(module.DeployError, match="0600"):
        module.load_env_file(env_file)


def test_compositions_pin_digests_isolate_state_and_bind_loopback() -> None:
    production = _compose(DEPLOY / "production.yml")
    demo = _compose(DEPLOY / "demo.yml")

    assert production["name"] != demo["name"]
    assert production["name"].startswith("hireex-production")
    assert demo["name"].startswith("hireex-demo")

    for document in (production, demo):
        hireex = document["services"]["hireex"]
        assert str(hireex["image"]).startswith("${HIREEX_IMAGE")
        assert hireex["healthcheck"]["test"]
        assert hireex["healthcheck"]["retries"] >= 3
        for port in hireex["ports"]:
            assert str(port).startswith("127.0.0.1:")
        caddy = document["services"]["caddy"]
        assert caddy["depends_on"]["hireex"]["condition"] == "service_healthy"
        assert any("/Caddyfile" in volume for volume in caddy["volumes"])

    caddy_ports = [str(port) for port in production["services"]["caddy"]["ports"]]
    assert "80:80" in caddy_ports
    assert "443:443" in caddy_ports
    for port in demo["services"]["caddy"]["ports"]:
        assert str(port).startswith("127.0.0.1:")

    production_volumes = {volume["name"] for volume in production["volumes"].values()}
    demo_volumes = {volume["name"] for volume in demo["volumes"].values()}
    assert all(name.startswith("hireex-production-") for name in production_volumes)
    assert all(name.startswith("hireex-demo-") for name in demo_volumes)
    assert production_volumes.isdisjoint(demo_volumes)
    assert production["networks"]["internal"]["name"] != demo["networks"]["internal"]["name"]

    production_env = production["services"]["hireex"]["environment"]
    assert production_env["HIREEX_SMTP_URL"].startswith("${HIREEX_SMTP_URL")
    assert production_env["HIREEX_LOCAL_SINGLE_USER"] == "false"

    demo_env = demo["services"]["hireex"]["environment"]
    assert demo_env["HIREEX_DEMO_MODE"] == "true"
    assert demo_env["HIREEX_DEMO_RESET_ON_START"] == "false"
    assert not any("SMTP" in key or "LEMON" in key or "STRIPE" in key for key in demo_env)

    demo_mounts = demo["services"]["hireex"]["volumes"]
    seed_mounts = [
        mount
        for mount in demo_mounts
        if isinstance(mount, dict) and mount.get("target") == "/demo-seed"
    ]
    assert len(seed_mounts) == 1
    assert seed_mounts[0]["read_only"] is True
    assert "HIREEX_DEMO_SEED_DIR" in seed_mounts[0]["source"]
    assert "hireex-demo-data:/data" in demo_mounts


def test_caddyfile_uses_placeholders_and_health_upstream() -> None:
    text = (DEPLOY / "Caddyfile").read_text(encoding="utf-8")
    assert "{$HIREEX_SITE_ADDRESS}" in text
    assert "{$HIREEX_TLS_EMAIL}" in text
    assert "reverse_proxy {$HIREEX_UPSTREAM}" in text
    assert "health_uri /api/healthz" in text
    assert "hireex.ai" not in text


def test_caddy_health_probe_host_passes_the_host_allowlist() -> None:
    """The active health probe must not send the upstream name as Host.

    The demo set HIREEX_ALLOWED_HOSTS to its public name only, so a probe with
    Host "hireex:8080" got 400 and Caddy served a public 503.
    """
    from api.middleware.host_allowlist import host_name

    text = (DEPLOY / "Caddyfile").read_text(encoding="utf-8")
    match = re.search(r"health_headers\s*\{\s*Host\s+(\S+)\s*\}", text)
    assert match, "Caddyfile must pin the health probe Host header"
    assert host_name(match.group(1)) in {"localhost", "127.0.0.1", "::1"}
    assert "example.test" not in text
    assert "auto_https off" not in text


def test_committed_deploy_files_hold_no_secret_or_real_domain() -> None:
    for path in (
        SCRIPT,
        DEPLOY / "production.yml",
        DEPLOY / "demo.yml",
        DEPLOY / "Caddyfile",
    ):
        text = path.read_text(encoding="utf-8")
        assert "hireex.ai" not in text, path
        assert "PRIVATE KEY" not in text, path
        assert "password=" not in text.lower(), path


@pytest.mark.parametrize(
    ("element", "filename"),
    [("new-config", "compose.personal.yaml"), ("lite-config", "compose.slots.yml")],
)
def test_personal_wizard_embeds_exact_compose_files(element: str, filename: str) -> None:
    """The downloadable HTML must work without a checkout or a network."""
    folder = DEPLOY / "personal"
    html = (folder / "Hireex-Start.html").read_text(encoding="utf-8")
    marker = f'<script type="text/plain" id="{element}">'
    assert html.count(marker) == 1
    embedded = html.split(marker)[1].split("</script>")[0].strip()
    assert embedded == (folder / filename).read_text(encoding="utf-8").strip()
    assert "connect-src 'none'" in html


def test_personal_compose_publishes_only_the_loopback_application() -> None:
    config = yaml.safe_load((DEPLOY / "personal/compose.personal.yaml").read_text())
    assert set(config["services"]) == {"hireex"}
    service = config["services"]["hireex"]
    assert service["image"].startswith("${HIREEX_IMAGE:?")
    assert service["ports"] == ["127.0.0.1:51075:8080"]
    assert service["environment"] == {
        "HIREEX_PORT": "8080",
        "HIREEX_ALLOW_REMOTE": "false",
        "HIREEX_LOCAL_SINGLE_USER": "true",
    }
    assert service["volumes"] == ["workspace:/data"]
    assert config["volumes"] == {"workspace": {}}
    assert "container_name" not in service
    assert "network_mode" not in service
    assert service["healthcheck"]["test"][-1] == "http://127.0.0.1:8080/api/healthz"


def test_personal_lite_override_replaces_ports_without_touching_storage() -> None:
    """A normal Compose merge would leave the original port exposed as well."""

    class OverrideLoader(yaml.SafeLoader):
        pass

    OverrideLoader.add_constructor(
        "!override", lambda loader, node: tuple(loader.construct_sequence(node))
    )
    raw = (DEPLOY / "personal/compose.slots.yml").read_text()
    assert yaml.load(raw, Loader=OverrideLoader) == {
        "services": {"hireex": {"ports": ("127.0.0.1:51075:8080",)}}
    }


def test_every_top_level_test_file_is_collected() -> None:
    """``python_files`` names files one by one, so an unlisted file never runs in CI."""

    known_unlisted = {
        "test_config_centralization.py",
        "test_dedupe_across_both_tables.py",
        "test_ingest_prefilter_routing.py",
    }
    config = tomllib.loads((ROOT / "pyproject.toml").read_text())
    listed = set(config["tool"]["pytest"]["ini_options"]["python_files"])
    present = {path.name for path in (ROOT / "tests").glob("test_*.py")}
    assert present - listed == known_unlisted
