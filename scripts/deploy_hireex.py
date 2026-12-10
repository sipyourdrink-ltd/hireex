#!/usr/bin/env python3
"""Apply the Hireex production or isolated demo composition.

The wrapper is deliberately conservative:

* It validates the host-side env file before anything else: images must be
  pinned by digest, production must carry authenticated mode, a JWT secret and
  SMTP, and the demo must carry no provider, billing, or mail credentials.
* It plans every command and executes nothing unless ``--apply`` is passed.
* Before an apply it records the target path of the existing ops inventory and
  runs its read-only preflight, unless that step is explicitly skipped.
* It keeps the previous image digest in a private state file so rollback needs
  no history from Git or the registry.
* The composition starts Caddy only after the Hireex container is healthy, the
  wrapper waits for readiness, then verifies ``/api/healthz`` from the public
  address. A failed verification rolls back to the recorded previous digest.

No secret value is printed, written to the state file, or placed in a command
line. The env file must be mode 0600 and is read, never echoed.

Usage:
    scripts/deploy_hireex.py --mode production --env-file /srv/hireex/production.env
    scripts/deploy_hireex.py --mode demo --env-file /srv/hireex/demo.env --apply
    scripts/deploy_hireex.py --mode production --env-file ... --rollback --apply
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
DEPLOY_DIR = ROOT / "deploy"
DEFAULT_ENV_DIR = Path("/srv/hireex")
DEFAULT_STATE_DIR = Path.home() / ".local" / "state" / "hireex-deploy"
DEFAULT_OPS_CANDIDATES = (
    Path.home() / "code" / "infra" / "deploy" / "scripts" / "deploy_check.py",
    Path.home() / "code" / "infra" / "deploy" / "deploy_check.py",
)

MODES = ("production", "demo")
DIGEST_RE = re.compile(r"^[^\s@]+@sha256:[0-9a-f]{64}$")
LABEL_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DEMO_FORBIDDEN_KEY = re.compile(
    r"(?i)(smtp|lemon|stripe|billing|payment|webhook|openai|anthropic|gemini|provider|api_key)"
)
PLACEHOLDER_SECRETS = frozenset(
    {"changeme", "change-me", "change_me", "secret", "password", "replace-me"}
)
MIN_JWT_SECRET_LENGTH = 32
HEALTH_TIMEOUT_SECONDS = 15
COMPOSE_WAIT_TIMEOUT_SECONDS = 240


class DeployError(RuntimeError):
    """A deployment was refused or failed; the message is safe to print."""


@dataclass(frozen=True)
class Release:
    mode: str
    domain: str
    site_address: str
    image: str
    caddy_image: str
    compose_file: Path
    project: str
    health_url: str
    seed_dir: Path | None = None


@dataclass
class DeploymentResult:
    mode: str
    image: str
    previous_image: str | None
    health_url: str
    commands: list[list[str]] = field(default_factory=list)
    dry_run: bool = False
    applied: bool = False
    rolled_back: bool = False


Runner = Callable[..., str]
Verifier = Callable[[str], bool]
Preflighter = Callable[[], dict[str, Any]]


def load_env_file(path: Path | str) -> dict[str, str]:
    """Read a ``KEY=VALUE`` file without expansion and without echoing it."""

    env_path = Path(path)
    if not env_path.is_file():
        raise DeployError(f"env file not found: {env_path}")
    permissions = stat.S_IMODE(env_path.stat().st_mode)
    if permissions & (stat.S_IRWXG | stat.S_IRWXO):
        raise DeployError(
            f"{env_path} must not be readable by group or others; chmod 0600 {env_path}"
        )
    values: dict[str, str] = {}
    for number, raw in enumerate(env_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise DeployError(f"{env_path}:{number}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise DeployError(f"{env_path}:{number}: invalid variable name")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def _require(env: Mapping[str, str], key: str, mode: str) -> str:
    value = str(env.get(key, "")).strip()
    if not value:
        raise DeployError(f"{key} is required for {mode} mode")
    return value


def _validate_digest(name: str, value: str) -> str:
    if not DIGEST_RE.fullmatch(value):
        raise DeployError(f"{name} must be pinned by digest (name@sha256:<64 hex>), got {value!r}")
    return value


def _validate_domain(value: str) -> str:
    domain = value.strip().lower()
    if "://" in domain or "/" in domain or ":" in domain:
        raise DeployError("HIREEX_DOMAIN must be a bare hostname without scheme or port")
    try:
        ipaddress.ip_address(domain)
    except ValueError:
        pass
    else:
        raise DeployError("HIREEX_DOMAIN must be a hostname, not an IP address")
    labels = domain.split(".")
    if len(labels) < 2 or not all(LABEL_RE.fullmatch(label) for label in labels):
        raise DeployError("HIREEX_DOMAIN is not a valid hostname")
    if domain in {"localhost", "localhost.localdomain"}:
        raise DeployError("HIREEX_DOMAIN must be a public hostname")
    return domain


def _validate_health_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise DeployError("HIREEX_VERIFY_URL must be an absolute http(s) URL")
    return value


def validate(mode: str, env: Mapping[str, str]) -> Release:
    """Validate one mode's settings and describe the composition to apply."""

    if mode not in MODES:
        raise DeployError(f"unknown deploy mode {mode!r}; choose one of {', '.join(MODES)}")
    image = _validate_digest("HIREEX_IMAGE", _require(env, "HIREEX_IMAGE", mode))
    caddy_image = _validate_digest(
        "HIREEX_CADDY_IMAGE", _require(env, "HIREEX_CADDY_IMAGE", mode)
    )
    domain = _validate_domain(_require(env, "HIREEX_DOMAIN", mode))
    tls_email = _require(env, "HIREEX_TLS_EMAIL", mode)
    if not EMAIL_RE.fullmatch(tls_email):
        raise DeployError("HIREEX_TLS_EMAIL must be an email address")

    allow_remote = _require(env, "HIREEX_ALLOW_REMOTE", mode)
    if allow_remote.lower() != "true":
        raise DeployError("HIREEX_ALLOW_REMOTE must be true for a public deployment")
    local_single_user = _require(env, "HIREEX_LOCAL_SINGLE_USER", mode)
    if local_single_user.lower() != "false":
        raise DeployError(
            "HIREEX_LOCAL_SINGLE_USER must be false: public deployments are authenticated"
        )

    allowed_hosts = {
        host.strip().lower()
        for host in _require(env, "HIREEX_ALLOWED_HOSTS", mode).split(",")
        if host.strip()
    }
    if domain not in allowed_hosts:
        raise DeployError(f"HIREEX_ALLOWED_HOSTS must include {domain}")

    secret = _require(env, "HIREEX_JWT_SECRET", mode)
    if len(secret) < MIN_JWT_SECRET_LENGTH or secret.lower() in PLACEHOLDER_SECRETS:
        raise DeployError(
            f"HIREEX_JWT_SECRET must be a generated secret of at least "
            f"{MIN_JWT_SECRET_LENGTH} characters"
        )

    if mode == "production":
        if domain.startswith("demo.") or domain.startswith("demo-"):
            raise DeployError("production mode must not serve the demo domain")
        smtp_url = _require(env, "HIREEX_SMTP_URL", mode)
        parts = urlsplit(smtp_url)
        if parts.scheme not in {"smtp", "smtps"} or not parts.hostname:
            raise DeployError("HIREEX_SMTP_URL must be an smtp:// or smtps:// URL with a host")
        smtp_from = _require(env, "HIREEX_SMTP_FROM", mode)
        if not EMAIL_RE.fullmatch(smtp_from):
            raise DeployError("HIREEX_SMTP_FROM must be an email address")
        site_address = str(env.get("HIREEX_SITE_ADDRESS", "")).strip() or f"https://{domain}"
        if site_address != f"https://{domain}":
            raise DeployError(
                "HIREEX_SITE_ADDRESS must be https://<HIREEX_DOMAIN>; TLS is terminated here"
            )
        seed_dir: Path | None = None
    else:
        if not (domain.startswith("demo.") or domain.startswith("demo-")):
            raise DeployError("demo mode must use its own demo domain, separate from production")
        if str(env.get("HIREEX_DEMO_MODE", "")).strip().lower() != "true":
            raise DeployError("HIREEX_DEMO_MODE must be true in demo mode")
        site_address = (
            str(env.get("HIREEX_SITE_ADDRESS", "")).strip() or f"http://{domain}"
        )
        if site_address != f"http://{domain}":
            raise DeployError(
                "HIREEX_SITE_ADDRESS must be http://<HIREEX_DOMAIN> in demo mode; "
                "the shared edge terminates TLS"
            )
        for key in env:
            if DEMO_FORBIDDEN_KEY.search(key):
                raise DeployError(
                    f"{key} is not allowed in demo mode: the demo disables mail, billing, "
                    "and provider side effects"
                )
        seed_dir = Path(_require(env, "HIREEX_DEMO_SEED_DIR", mode)).expanduser()
        if not seed_dir.is_dir():
            raise DeployError(f"demo seed directory does not exist: {seed_dir}")
        if not any(entry.is_file() for entry in seed_dir.iterdir()):
            raise DeployError(f"demo seed directory is empty: {seed_dir}")

    health_url = str(env.get("HIREEX_VERIFY_URL", "")).strip() or (
        f"https://{domain}/api/healthz"
    )
    _validate_health_url(health_url)

    return Release(
        mode=mode,
        domain=domain,
        site_address=site_address,
        image=image,
        caddy_image=caddy_image,
        compose_file=DEPLOY_DIR / f"{mode}.yml",
        project=f"hireex-{mode}",
        health_url=health_url,
        seed_dir=seed_dir,
    )


def _compose(release: Release, *arguments: str) -> list[str]:
    return [
        "docker",
        "compose",
        "--project-name",
        release.project,
        "-f",
        str(release.compose_file),
        *arguments,
    ]


def _default_run(
    command: list[str],
    *,
    env: dict[str, str],
    cwd: Path | None = None,
    timeout: int = 600,
) -> str:
    completed = subprocess.run(
        command,
        cwd=str(cwd or ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        tail = detail[-1] if detail else "no output"
        raise DeployError(
            f"command failed ({completed.returncode}): {' '.join(command)}: {tail[:500]}"
        )
    return completed.stdout


def _http_health(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=HEALTH_TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read(4096) or b"{}")
            return response.status == 200 and payload.get("ready") is True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _default_ops_preflight() -> dict[str, Any]:
    configured = os.environ.get("HIREEX_OPS_CHECK")
    candidates = [Path(configured).expanduser()] if configured else list(DEFAULT_OPS_CANDIDATES)
    script = next((candidate for candidate in candidates if candidate.is_file()), None)
    if script is None:
        raise DeployError(
            "ops inventory preflight not found; set HIREEX_OPS_CHECK to the ops "
            "deploy_check.py path or pass --skip-ops-preflight with an explicit reason"
        )
    completed = subprocess.run(
        [sys.executable, str(script), "preflight"],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        raise DeployError(
            f"ops preflight failed ({completed.returncode}): "
            f"{detail[-1][:500] if detail else 'no output'}"
        )
    return {"path": str(script), "output": completed.stdout.strip()[-2000:]}


def _state_file(state_dir: Path, mode: str) -> Path:
    return state_dir / f"{mode}.json"


def _load_state(state_dir: Path, mode: str) -> dict[str, Any]:
    path = _state_file(state_dir, mode)
    if not path.is_file():
        return {}
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DeployError(f"cannot read deployment state {path}: {exc}") from None
    if not isinstance(state, dict):
        raise DeployError(f"deployment state {path} is not an object")
    return state


def _save_state(state_dir: Path, mode: str, state: dict[str, Any]) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    state_dir.chmod(0o700)
    state["updated_at"] = datetime.now(UTC).isoformat()
    descriptor, temporary = tempfile.mkstemp(prefix=".state-", dir=state_dir)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, _state_file(state_dir, mode))
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _run_environment(env: Mapping[str, str], release: Release, image: str) -> dict[str, str]:
    run_env = dict(os.environ)
    run_env.update({key: str(value) for key, value in env.items()})
    run_env.setdefault("HIREEX_SITE_ADDRESS", release.site_address)
    run_env["HIREEX_IMAGE"] = image
    return run_env


def deploy(
    mode: str,
    env: Mapping[str, str],
    *,
    state_dir: Path | str,
    apply: bool,
    rollback: bool = False,
    run: Runner = _default_run,
    verify: Verifier = _http_health,
    ops_preflight: Preflighter | None = None,
) -> DeploymentResult:
    """Plan, and only with ``apply`` execute, one mode's deployment."""

    release = validate(mode, env)
    state_path_dir = Path(state_dir).expanduser()
    state = _load_state(state_path_dir, mode)

    if rollback:
        if not state.get("previous_image"):
            raise DeployError(
                "no previous release recorded for this mode; nothing to roll back"
            )
        target_image = str(state["previous_image"])
    else:
        target_image = release.image

    commands = [
        _compose(release, "pull", "hireex", "caddy"),
        _compose(
            release,
            "up",
            "-d",
            "--wait",
            "--wait-timeout",
            str(COMPOSE_WAIT_TIMEOUT_SECONDS),
            "--remove-orphans",
        ),
    ]
    result = DeploymentResult(
        mode=mode,
        image=target_image,
        previous_image=state.get("previous_image"),
        health_url=release.health_url,
        commands=commands,
        dry_run=not apply,
    )
    if not apply:
        return result

    preflight = (ops_preflight or _default_ops_preflight)()
    run_env = _run_environment(env, release, target_image)
    for command in commands:
        run(command, env=run_env)

    if not verify(release.health_url):
        live_image = state.get("current_image") or state.get("previous_image")
        if not rollback and live_image and live_image != target_image:
            rollback_env = _run_environment(env, release, str(live_image))
            run(commands[1], env=rollback_env)
            restored = verify(release.health_url)
            _save_state(
                state_path_dir,
                mode,
                {
                    **state,
                    "mode": mode,
                    "domain": release.domain,
                    "current_image": live_image,
                    "last_failed_image": target_image,
                    "ops_preflight": preflight,
                },
            )
            if not restored:
                raise DeployError(
                    "health check failed after upgrade and the previous release did not "
                    "recover; the previous digest is still recorded, investigate by hand"
                )
            raise DeployError(
                f"health check failed after upgrade; rolled back to {live_image}"
            )
        raise DeployError("health check failed; traffic was never switched to the new release")

    current_image = state.get("current_image")
    if rollback:
        new_state: dict[str, Any] = {
            "mode": mode,
            "domain": release.domain,
            "current_image": target_image,
            "previous_image": None,
            "rolled_back_from": current_image,
            "last_failed_image": state.get("last_failed_image"),
            "ops_preflight": preflight,
        }
        result.rolled_back = True
    else:
        new_state = {
            "mode": mode,
            "domain": release.domain,
            "current_image": target_image,
            "previous_image": current_image if current_image != target_image else state.get(
                "previous_image"
            ),
            "last_failed_image": state.get("last_failed_image"),
            "ops_preflight": preflight,
        }
    history = list(state.get("history", []))
    history.append(
        {
            "image": target_image,
            "at": datetime.now(UTC).isoformat(),
            "rollback": rollback,
        }
    )
    new_state["history"] = history[-20:]
    _save_state(state_path_dir, mode, new_state)
    result.applied = True
    return result


def _human_plan(result: DeploymentResult, release: Release) -> str:
    lines = [
        f"hireex-deploy: mode={result.mode} project={release.project}",
        f"hireex-deploy: compose={release.compose_file.relative_to(ROOT)}",
        f"hireex-deploy: image={result.image}",
        f"hireex-deploy: previous={result.previous_image or 'none'}",
        f"hireex-deploy: health={result.health_url}",
    ]
    if release.seed_dir is not None:
        lines.append(f"hireex-deploy: demo seed (read-only)={release.seed_dir}")
    lines.extend(f"hireex-deploy: plan: {' '.join(command)}" for command in result.commands)
    if result.dry_run:
        lines.append(
            "hireex-deploy: dry run: nothing was executed; pass --apply to deploy"
        )
    elif result.rolled_back:
        lines.append("hireex-deploy: rollback applied and verified")
    else:
        lines.append("hireex-deploy: deployed and verified")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Validate, dry-run, apply, or roll back a Hireex composition."
    )
    parser.add_argument("--mode", choices=MODES, default="production")
    parser.add_argument(
        "--env-file",
        default=None,
        help=f"mode 0600 env file (default: {DEFAULT_ENV_DIR}/<mode>.env)",
    )
    parser.add_argument(
        "--state-dir",
        default=None,
        help=f"private state directory (default: {DEFAULT_STATE_DIR})",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="execute the plan; without this flag the wrapper only validates",
    )
    parser.add_argument(
        "--rollback",
        action="store_true",
        help="re-apply the previously recorded digest (requires --apply)",
    )
    parser.add_argument(
        "--skip-ops-preflight",
        action="store_true",
        help="skip the existing ops inventory preflight (record why outside Git)",
    )
    parser.add_argument("--json", action="store_true", help="print the plan as JSON")
    args = parser.parse_args(argv)

    env_file = Path(args.env_file) if args.env_file else DEFAULT_ENV_DIR / f"{args.mode}.env"
    state_dir = Path(args.state_dir) if args.state_dir else DEFAULT_STATE_DIR
    preflight: Preflighter | None = (
        (lambda: {"skipped": True}) if args.skip_ops_preflight else None
    )

    try:
        environment = load_env_file(env_file)
        release = validate(args.mode, environment)
        if args.rollback and not args.apply:
            raise DeployError("--rollback requires --apply; the default is a dry run")
        result = deploy(
            args.mode,
            environment,
            state_dir=state_dir,
            apply=args.apply,
            rollback=args.rollback,
            ops_preflight=preflight,
        )
    except DeployError as exc:
        print(f"hireex-deploy: {exc}", file=sys.stderr)
        return 2

    if args.json:
        payload = {
            "mode": result.mode,
            "compose": str(release.compose_file.relative_to(ROOT)),
            "image": result.image,
            "previous_image": result.previous_image,
            "health_url": result.health_url,
            "dry_run": result.dry_run,
            "applied": result.applied,
            "commands": result.commands,
        }
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(_human_plan(result, release))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
