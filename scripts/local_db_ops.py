#!/usr/bin/env python3
import contextlib
from datetime import datetime
import os
from pathlib import Path
import shlex
import subprocess
import sys
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
BACKUPS_DIR = ROOT / "backups"
ENV_FILE = ROOT / ".env"


def run(
    cmd: str, cwd: Path | None = None, timeout: int | None = None, check: bool = True
) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        shell=True,
        check=check,
        timeout=timeout,
        text=True,
    )


def get_env_dsn() -> str | None:
    # Prefer environment
    dsn = os.environ.get("HIREEX_DATABASE__URL")
    if dsn:
        return dsn.strip().strip('"')
    # Fallback to .env
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.startswith("HIREEX_DATABASE__URL="):
                return line.split("=", 1)[1].strip().strip('"')
    return None


def to_libpq_url(url: str) -> str:
    # Convert postgresql+asyncpg:// → postgresql:// for libpq tools
    return url.replace("postgresql+asyncpg://", "postgresql://")


def _parse_dsn(url: str):
    if not url:
        return None
    # Normalize scheme for parsing
    url = url.replace("postgresql+asyncpg://", "postgresql://")
    u = urlparse(url)
    username = u.username or "postgres"
    password = u.password or "postgres"
    hostname = u.hostname or "127.0.0.1"
    port = u.port or 5432
    dbname = (u.path or "/postgres").lstrip("/") or "postgres"
    return {
        "user": username,
        "password": password,
        "host": hostname,
        "port": int(port),
        "db": dbname,
        "is_local": hostname in {"127.0.0.1", "localhost", "::1"},
    }


def _get_local_params():
    # Allow explicit overrides via typed Settings (MT-17 — was bare
    # ``os.getenv("LOCAL_DB_*")`` calls). ``LocalDbSettings`` reads the
    # five ``LOCAL_DB_{HOST,PORT,USER,PASSWORD,NAME}`` env vars; if any
    # is unset we fall back to the DSN-based inference path below.
    from core.config import LocalDbSettings  # local import to keep CLI fast

    ldb = LocalDbSettings()
    env_local = {
        "host": ldb.host,
        "port": ldb.port,
        "user": ldb.user,
        "password": ldb.password,
        "db": ldb.name,
    }
    if all(env_local.values()):
        return {
            "host": env_local["host"],
            "port": int(env_local["port"]),
            "user": env_local["user"],
            "password": env_local["password"],
            "db": env_local["db"],
        }

    # Try to infer from HIREEX_DATABASE__URL if it points to localhost
    dsn = get_env_dsn()
    parsed = _parse_dsn(dsn) if dsn else None
    if parsed and parsed["is_local"]:
        return parsed

    # Fallback defaults for our local compose
    return {
        "host": "127.0.0.1",
        "port": 5432,
        "user": "postgres",
        "password": "postgres",
        "db": "postgres",
    }


def ensure_local_db_up() -> None:
    # Start only the db service; keep redis as is
    run("docker compose up -d db", cwd=ROOT)
    # Wait until psql can connect
    p = _get_local_params()
    for _i in range(60):
        try:
            run(
                f"PGPASSWORD={shlex.quote(p['password'])} psql -h {shlex.quote(p['host'])} -p {p['port']} -U {shlex.quote(p['user'])} -d {shlex.quote(p['db'])} -c 'SELECT 1;' >/dev/null",
                timeout=3,
                check=True,
            )
            return
        except Exception:
            import time

            time.sleep(1)
    raise RuntimeError("Local DB not reachable after 60s")


def backup_cloud() -> Path:
    BACKUPS_DIR.mkdir(exist_ok=True)
    dsn = get_env_dsn()
    if not dsn:
        raise RuntimeError("HIREEX_DATABASE__URL is not set in env or .env")
    libpq = to_libpq_url(dsn)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    out = BACKUPS_DIR / f"backup_{ts}.sql"
    masked = libpq.split("@")
    if len(masked) == 2:
        masked[0] = masked[0].split(":")[0] + ":***"
    run(
        f"pg_dump {shlex.quote(libpq)} > {shlex.quote(str(out))}", cwd=ROOT, timeout=600
    )
    out.stat().st_size
    return out


def latest_backup() -> Path:
    files = sorted(
        BACKUPS_DIR.glob("backup_*.sql"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    if not files:
        raise FileNotFoundError("No backups found in backups/; run backup first")
    return files[0]


def restore_to_local(sql_file: Path) -> None:
    if not sql_file.exists():
        raise FileNotFoundError(sql_file)
    ensure_local_db_up()
    p = _get_local_params()
    # Reset public schema for idempotency
    reset_sql = """
DO $$
BEGIN
  PERFORM 1 FROM pg_namespace WHERE nspname = 'public';
  IF FOUND THEN
    EXECUTE 'DROP SCHEMA public CASCADE';
  END IF;
  EXECUTE 'CREATE SCHEMA public';
  EXECUTE 'GRANT ALL ON SCHEMA public TO postgres';
  EXECUTE 'GRANT ALL ON SCHEMA public TO public';
END$$;
"""
    run(
        f"PGPASSWORD={shlex.quote(p['password'])} psql -v ON_ERROR_STOP=1 -h {shlex.quote(p['host'])} -p {p['port']} -U {shlex.quote(p['user'])} -d {shlex.quote(p['db'])} -c {shlex.quote(reset_sql)}",
        timeout=30,
        check=True,
        cwd=ROOT,
    )
    # Apply backup (no timeout since it can be large; but keep a generous cap)
    run(
        f"PGPASSWORD={shlex.quote(p['password'])} psql -v ON_ERROR_STOP=1 -h {shlex.quote(p['host'])} -p {p['port']} -U {shlex.quote(p['user'])} -d {shlex.quote(p['db'])} -f {shlex.quote(str(sql_file))}",
        timeout=1800,
        check=True,
        cwd=ROOT,
    )
    # Verify basic objects
    run(
        f"PGPASSWORD={shlex.quote(p['password'])} psql -h {shlex.quote(p['host'])} -p {p['port']} -U {shlex.quote(p['user'])} -d {shlex.quote(p['db'])} -c '\\dt'",
        timeout=10,
    )


def set_env_to_local() -> None:
    # Save cloud copy
    if ENV_FILE.exists():
        cloud = ROOT / ".env.cloud"
        if not cloud.exists():
            cloud.write_text(ENV_FILE.read_text(encoding="utf-8"), encoding="utf-8")
    # Write local DSN using either LOCAL_DB_* overrides or defaults
    p = _get_local_params()
    local_dsn = f"postgresql+asyncpg://{p['user']}:{p['password']}@{p['host']}:{p['port']}/{p['db']}"
    lines = []
    if ENV_FILE.exists():
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()
    new_lines = []
    replaced = False
    for line in lines:
        if line.startswith("HIREEX_DATABASE__URL="):
            new_lines.append(f"HIREEX_DATABASE__URL={local_dsn}")
            replaced = True
        else:
            new_lines.append(line)
    if not replaced:
        new_lines.append(f"HIREEX_DATABASE__URL={local_dsn}")
    (ROOT / ".env").write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def table_count(dsn: str, table: str) -> int:
    libpq = to_libpq_url(dsn)
    cmd = f"psql {shlex.quote(libpq)} -t -A -c 'SELECT COUNT(*) FROM {table};'"
    cp = run(cmd, cwd=ROOT, timeout=20, check=True)
    return int(cp.stdout.strip() or "0")


def verify_counts() -> None:
    # Try to read cloud DSN from .env.cloud if present, else use env override
    cloud_dsn = None
    env_cloud = ROOT / ".env.cloud"
    if env_cloud.exists():
        for line in env_cloud.read_text(encoding="utf-8").splitlines():
            if line.startswith("HIREEX_DATABASE__URL="):
                cloud_dsn = line.split("=", 1)[1].strip().strip('"')
                break
    if not cloud_dsn:
        cloud_dsn = os.environ.get("HIREEX_DATABASE__URL")

    # Local DSN derived from _get_local_params
    p = _get_local_params()
    local_dsn = (
        f"postgresql://{p['user']}:{p['password']}@{p['host']}:{p['port']}/{p['db']}"
    )

    # Query counts
    with contextlib.suppress(Exception):
        table_count(cloud_dsn, "job_listings") if cloud_dsn else -1
    table_count(local_dsn, "job_listings")


def app_smoke_checks() -> None:
    # check-db
    run("timeout 30s python3 __main__.py check-db -t 10", cwd=ROOT, check=False)
    # list-jobs
    run("timeout 30s python3 __main__.py list-jobs --limit 5", cwd=ROOT, check=False)
    # ingest (dry-run tiny)
    run(
        "timeout 30s python3 __main__.py ingest 'Python Developer' --limit 1 --dry-run --prefilter",
        cwd=ROOT,
        check=False,
    )
    # score (batch 1)
    run(
        "timeout 30s python3 __main__.py score --batch-size 1 --timeout 25",
        cwd=ROOT,
        check=False,
    )


def main() -> None:
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument(
        "action",
        choices=["backup", "restore", "up", "switch-local", "verify", "smoke", "all"],
    )
    args = p.parse_args()

    if args.action == "backup":
        backup_cloud()
    elif args.action == "up":
        ensure_local_db_up()
    elif args.action == "restore":
        ensure_local_db_up()
        sql = latest_backup()
        restore_to_local(sql)
    elif args.action == "switch-local":
        set_env_to_local()
    elif args.action == "verify":
        verify_counts()
    elif args.action == "smoke":
        app_smoke_checks()
    elif args.action == "all":
        # Orchestrate full flow
        backup_cloud()
        ensure_local_db_up()
        restore_to_local(latest_backup())
        set_env_to_local()
        verify_counts()
        app_smoke_checks()


if __name__ == "__main__":
    sys.exit(main())
