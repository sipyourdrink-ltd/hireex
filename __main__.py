"""
Main entry point for the HireEx Rebirth application.

Provides CLI interface for job ingestion, scoring, and management operations.
All operations are designed for production use with proper error handling,
logging, and observability features.
"""

import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import socket
import sys
import time
from typing import Annotated

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from sqlalchemy import select
import structlog
import typer

"""Bootstrap import path so package-internal absolute imports work via -m."""
# When executing `python -m rebirth` from the repository root, absolute imports
# like `from core...` or `from flows...` refer to modules inside this directory.
# Ensure this directory is on sys.path before importing local packages.
current_dir = os.path.dirname(__file__)
if current_dir and current_dir not in sys.path:
    sys.path.insert(0, current_dir)

from core.config import _default_user_id, get_settings_for_user  # noqa: E402
from core.db.engine import check_database_connection  # noqa: E402
from flows.ingest import ingest_jobs  # noqa: E402
from flows.score import score_jobs  # noqa: E402
from flows.update import update_jobs  # noqa: E402
from flows.verify_jobs import verify_jobs  # noqa: E402

# Configure structured logging with performance optimizations
log_level = os.environ.get("LOG_LEVEL", "INFO").upper()

# Configure structlog for better observability
structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.JSONRenderer()
        if os.getenv("JSON_LOGS")
        else structlog.dev.ConsoleRenderer(),
    ],
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    wrapper_class=structlog.stdlib.BoundLogger,
    cache_logger_on_first_use=True,
)

logging.basicConfig(
    level=getattr(logging, log_level),
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = structlog.get_logger(__name__)
console = Console()

app = typer.Typer(
    name="hireex-rebirth",
    help="HireEx Rebirth - AI-powered job search and evaluation system",
    add_completion=False,
    rich_markup_mode="markdown",
)


@asynccontextmanager
async def error_handler():
    """Context manager for consistent error handling across commands."""
    try:
        yield
    except KeyboardInterrupt:
        console.print("\n⚠️  Operation cancelled by user", style="yellow")
        sys.exit(130)
    except Exception as e:
        logger.error("Unexpected error occurred", error=str(e), exc_info=True)
        console.print(f"❌ Unexpected error: {e}", style="red")
        sys.exit(1)


@app.command("web")
def web_command(
    host: Annotated[str, typer.Option("--host", help="Bind address")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="TCP port")] = 8000,
    reload: Annotated[
        bool,
        typer.Option("--reload", help="Enable uvicorn --reload (dev only)"),
    ] = False,
) -> None:
    """Start the HireEx API (FastAPI + uvicorn) for the Next.js dashboard.

    Defaults to ``127.0.0.1:8000``. ``--reload`` stays off by default
    because the scoring pipeline imports heavy modules at startup and
    reloader churn makes the first request slow.
    """
    import uvicorn

    uvicorn.run(
        "api.main:app",
        host=host,
        port=port,
        reload=reload,
        log_level="info",
    )


@app.command("check-db")
def check_database(
    timeout: Annotated[
        int, typer.Option("--timeout", "-t", help="Connection timeout in seconds")
    ] = 10,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Show detailed connection info")
    ] = False,
) -> int:
    """
    Check database connectivity and configuration with enhanced diagnostics.

    Validates database connection, DNS resolution, and basic connectivity.
    Provides troubleshooting information for connection issues.
    """
    console.print(
        Panel.fit(
            "Checking database connection...",
            title="HireEx",
            border_style="blue",
        ),
    )

    # MT-03: ``check-db`` is a sysadmin command — DB URL is process-global
    # by design, so the admin user's settings are the right boundary.
    settings = get_settings_for_user(_default_user_id())
    db_url_safe = (
        settings.database.url.split("@")[0]
        + "@"
        + settings.database.url.split("@")[1].split("/")[0]
    )

    console.print(
        f"Database URL: {db_url_safe.split(':')[0]}:***@{db_url_safe.split('@')[1]}"
    )

    # Check connection with timeout
    try:
        is_connected, error = asyncio.run(
            asyncio.wait_for(check_database_connection(), timeout=timeout),
        )
    except TimeoutError:
        console.print(
            f"❌ Database connection check timed out after {timeout}s", style="red"
        )
        return 1

    if is_connected:
        console.print("✅ Database connection successful!", style="green")
        return 0
    console.print(f"❌ Database connection failed: {error}", style="red")
    console.print("\n[bold]Troubleshooting tips:[/bold]")
    console.print("1. Check that the database hostname is correct")
    console.print("2. Verify network connectivity to the database")
    console.print("3. Confirm that database credentials are valid")
    console.print("4. Check if VPN or firewall is blocking the connection")
    return 1


@app.command("check-dns")
def check_dns() -> int | None:
    """
    Check DNS resolution for the database hostname.
    """
    console.print(
        Panel.fit(
            "Checking DNS resolution for database hostname...",
            title="HireEx",
            border_style="blue",
        ),
    )

    # MT-03: ``check-dns`` is a sysadmin command — admin settings only.
    settings = get_settings_for_user(_default_user_id())
    db_url = settings.database.url

    # Extract hostname
    try:
        parts = db_url.split("@")
        if len(parts) < 2:
            console.print(
                "❌ Invalid database URL format. Expected format: postgresql+asyncpg://user:pass@hostname:port/dbname",
                style="red",
            )
            return 1

        hostname = parts[1].split(":")[0].split("/")[0]
        console.print(f"Database hostname: {hostname}")

        # Check if it's a local hostname
        is_local = hostname in ("localhost", "127.0.0.1", "::1")
        if is_local:
            console.print(
                "✅ Using local database - no DNS resolution needed", style="green"
            )
            return 0

        # Try to resolve hostname
        try:
            ip_address = socket.gethostbyname(hostname)
            console.print(
                f"✅ DNS resolution successful: {hostname} -> {ip_address}",
                style="green",
            )

            # Try to connect to the port
            port = int(parts[1].split(":")[1].split("/")[0])
            console.print(f"Testing connection to {ip_address}:{port}...")

            try:
                sock = socket.create_connection((ip_address, port), timeout=5)
                sock.close()
                console.print(
                    f"✅ Connection to {ip_address}:{port} successful", style="green"
                )
            except Exception as e:
                console.print(
                    f"❌ Connection to {ip_address}:{port} failed: {e}", style="red"
                )
                console.print("\n[bold]Troubleshooting tips:[/bold]")
                console.print("1. Check if a firewall is blocking the connection")
                console.print("2. Verify that the database server is running")
                console.print("3. Check if VPN is required to access the database")
                return 1

            return 0
        except socket.gaierror as e:
            console.print(f"❌ DNS resolution failed: {e}", style="red")
            console.print("\n[bold]Troubleshooting tips:[/bold]")
            console.print("1. Check if the hostname is correct")
            console.print("2. Verify your internet connection")
            console.print("3. Check if DNS service is working")
            console.print("4. Try using a different DNS server")
            console.print("5. Consider using a local database instance instead")
            return 1
    except Exception as e:
        console.print(f"❌ Error parsing database URL: {e}", style="red")
        return 1


@app.command("ingest")
def ingest_command(
    query: Annotated[str | None, typer.Argument(help="Job search query")] = None,
    location: Annotated[
        str | None, typer.Option("--location", "-l", help="Location filter")
    ] = None,
    source: Annotated[
        str | None,
        typer.Option(
            "--source",
            "-s",
            help=(
                "Job source name (e.g. 'linkedin', 'jobspy_indeed', 'greenhouse', "
                "'remoteok'). Use 'all' or omit to iterate every source enabled "
                "in /settings, running them concurrently with asyncio.gather."
            ),
        ),
    ] = None,
    limit: Annotated[
        int | None, typer.Option("--limit", help="Maximum number of results")
    ] = None,
    time_period: Annotated[
        str | None,
        typer.Option(
            "--time",
            "-t",
            help="Time filter: day, week, month, all",
        ),
    ] = None,
    fetch_details: Annotated[
        bool,
        typer.Option(
            "--fetch-details/--no-fetch-details",
            help="Fetch detailed job information",
        ),
    ] = True,
    prefilter: Annotated[
        bool,
        typer.Option(
            "--prefilter/--no-prefilter",
            help="Enable LLM prefiltering to route irrelevant jobs to filtered_jobs table",
        ),
    ] = False,
    prefilter_threshold: Annotated[
        float | None,
        typer.Option(
            "--prefilter-threshold",
            help="Prefilter relevance threshold (0.0-1.0). Jobs below threshold go to filtered_jobs.",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Show what would be done without actually doing it",
        ),
    ] = False,
    endless: Annotated[
        bool,
        typer.Option(
            "--endless",
            help="Continuously ingest all search queries every 15 minutes until stopped",
        ),
    ] = False,
    reset_checkpoint: Annotated[
        bool,
        typer.Option(
            "--reset-checkpoint",
            help="Clear .hireex/checkpoint.json before starting so previously-scraped "
            "(query, location, filters) combos are rescraped.",
        ),
    ] = False,
    user_id: Annotated[
        str | None,
        typer.Option(
            "--user-id",
            help=(
                "Email of target user; loads "
                "config/user_settings/{email}.toml + "
                "config/queries/{email}.toml. MT-03: defaults to "
                "Settings.auth.default_user (admin)."
            ),
        ),
    ] = None,
) -> None:
    """
    Ingest jobs from specified source with enhanced error handling.

    Supports multiple job sources and provides detailed progress reporting.
    Uses optimized batch processing and duplicate detection.

    Use --endless to continuously ingest jobs from all configured search queries.
    """
    # T-322: optional checkpoint reset BEFORE loading settings/queries so the
    # first cycle starts with a clean slate.
    if reset_checkpoint:
        from core.checkpoint import IngestCheckpoint

        IngestCheckpoint().reset()
        console.print(
            "🧹 Checkpoint reset: .hireex/checkpoint.json cleared", style="yellow"
        )

    # MT-03: per-user settings + queries. ``--user-id`` left unset
    # falls back to the admin email so the legacy single-user CLI keeps
    # working without flag noise.
    user_id = user_id or _default_user_id()
    settings = get_settings_for_user(user_id)

    # Use default limit from settings if not provided
    if limit is None:
        limit = settings.ingestion.default_limit
        logger.info(f"Using default limit from settings: {limit}")

    # Detect implicit time filter when user passes it as the only positional argument
    if (
        time_period is None
        and query
        and query.lower() in {"day", "week", "month", "24h", "7d", "30d", "all"}
    ):
        time_period = query.lower()
        query = None

    # Load search queries from config if not provided in CLI.
    # feat/tune-remote: cross-product each keyword with the configured
    # `[search.linkedin.locations].primary` fan-out so one "Applied AI
    # Engineer" run hits Remote + EU + UK + DE + NL + FR + ES. The
    # per-query `location` in the flat `[[search_queries]]` list becomes
    # the fallback only when the fan-out list is empty.
    search_queries = []
    if not query:
        from core.config import get_search_queries_for_user

        _sq = get_search_queries_for_user(user_id)
        configured_queries = _sq.search_queries
        fanout_locations: list[str] = list(_sq.search.linkedin.locations.primary)
        if configured_queries:
            if fanout_locations:
                search_queries = [
                    (q.keywords, loc)
                    for q in configured_queries
                    for loc in fanout_locations
                ]
            else:
                search_queries = [(q.keywords, q.location) for q in configured_queries]
        else:
            # Fallback if no queries are configured
            search_queries = [("Python Developer", "Remote")]
    else:
        search_queries = [(query, location)]

    # Resolve which source(s) this cycle hits. ``--source`` absent or
    # ``all`` fan-outs across every currently-enabled adapter from the
    # /settings registry so a single ingest proc exercises the whole
    # pipeline (was: silently stuck on LinkedIn only).
    from core.sources import get_enabled_names

    if source is None or source.lower() == "all":
        # MT-112: scope to invoking user so the CLI honors per-tenant toggles.
        sources_to_run: list[str] = get_enabled_names(user_id=user_id)
        if not sources_to_run:
            console.print(
                "❌ No sources enabled in /settings. Flip at least one on and retry.",
                style="red",
            )
            sys.exit(1)
    else:
        sources_to_run = [source]

    console.print(
        f"ingest fan-out: {', '.join(sources_to_run)}",
        style="cyan",
        highlight=False,
    )

    # One ingestion cycle runs the full (query × location) grid for a
    # single source. The outer driver gathers these per-source
    # coroutines concurrently (below) so LinkedIn's slow Voyager path
    # doesn't block fast RSS / ATS feeds.
    async def run_ingestion_cycle_for(current_source: str):
        total_saved = 0
        total_failed = 0
        total_skipped = 0

        for current_query, current_location in search_queries:
            _loc_str = current_location or "any"
            console.print(
                f'-> ingest · src={current_source} · q="{current_query}" · loc="{_loc_str}" · limit={limit}',
                highlight=False,
            )

            # Credentials are resolved by the adapter inside ingest_jobs()
            # via the registry — the CLI no longer branches per source.

            # Run the flow with proper error handling
            try:
                if dry_run:
                    console.print(
                        "🔍 DRY RUN - No actual ingestion will be performed",
                        style="yellow",
                    )

                result = await ingest_jobs(
                    current_query,
                    current_location,
                    current_source,
                    limit,
                    fetch_details,
                    prefilter_enabled=prefilter,
                    prefilter_threshold=prefilter_threshold,
                    time_filter=time_period,
                )

                # Enhanced result reporting — compact single line per cycle,
                # plus one optional detail line when any pre-LLM drops fired.
                if isinstance(result, dict):
                    _saved = result.get("saved", 0)
                    _fetched = result.get("total_fetched", 0)
                    _filtered = result.get("filtered", 0)
                    _skipped = result.get("skipped", 0)
                    _failed = result.get("failed", 0)
                    pf_drop = result.get("prefilter_dropped", 0)
                    console.print(
                        f'v ingest cycle · q="{current_query}" · '
                        f"fetched={_fetched} saved={_saved} dup={_skipped} "
                        f"off-topic={pf_drop} llm-filtered={_filtered} failed={_failed}",
                        highlight=False,
                    )
                    if pf_drop > 0:
                        console.print(
                            f"  · off-topic breakdown: "
                            f"title={result.get('prefilter_dropped_title', 0)} "
                            f"company={result.get('prefilter_dropped_company', 0)} "
                            f"fuzz={result.get('prefilter_dropped_fuzz', 0)} "
                            f"user_reject={result.get('prefilter_dropped_user_reject', 0)}",
                            highlight=False,
                        )
                    total_saved += _saved
                    total_failed += _failed
                    total_skipped += _skipped
                else:
                    console.print(
                        f"v ingest cycle · saved={len(result)}", highlight=False
                    )
                    total_saved += len(result)

            except KeyboardInterrupt:
                console.print("\n⚠️  Ingestion cancelled by user", style="yellow")
                if endless:
                    pass  # Exit the endless loop
                sys.exit(130)
            except Exception as e:
                logger.error("Ingestion failed", error=str(e), exc_info=True)
                console.print(f"❌ Error ingesting jobs: {e}", style="red")
                if not endless:
                    sys.exit(1)
                else:
                    console.print(
                        "⚠️  Continuing endless mode despite error...", style="yellow"
                    )

        # T-322: full pass completed without interruption — reset the
        # checkpoint so the next cycle starts clean.
        from core.checkpoint import IngestCheckpoint

        IngestCheckpoint().reset()
        logger.info("--full-pass-done")
        console.print("🔄 ingest full pass complete; checkpoint reset", style="dim")

        return total_saved, total_failed, total_skipped

    async def run_all_sources_once() -> tuple[int, int, int]:
        """Fan out per-source ingest cycles via ``asyncio.gather``.

        Each source's (query × location) grid runs sequentially — so
        per-source rate limits / adapter state stay respected — but the
        different sources run concurrently, so LinkedIn's slow Voyager
        doesn't block a fast RemoteOK / WWR cycle.
        """
        results = await asyncio.gather(
            *(run_ingestion_cycle_for(s) for s in sources_to_run),
            return_exceptions=True,
        )
        agg_saved = agg_failed = agg_skipped = 0
        for src, r in zip(sources_to_run, results, strict=False):
            if isinstance(r, BaseException):
                console.print(f"❌ source '{src}' crashed: {r}", style="red")
                # Preserve the traceback for the operator — console line alone
                # drops __traceback__, leaving on-call blind to the root cause.
                logger.error(
                    "source_crashed",
                    source=src,
                    error=str(r),
                    error_type=type(r).__name__,
                    exc_info=r,
                )
                continue
            s, f, sk = r
            agg_saved += s
            agg_failed += f
            agg_skipped += sk
        return agg_saved, agg_failed, agg_skipped

    # Main execution logic
    try:
        if endless:
            console.print(
                "Running in endless mode - press Ctrl+C to stop", style="yellow"
            )
            while True:
                saved, failed, skipped = asyncio.run(run_all_sources_once())
                console.print(
                    f"\nCycle complete: {saved} saved, {failed} failed, {skipped} skipped",
                    style="green",
                )
                console.print("Waiting 15 minutes before next cycle...", style="yellow")
                time.sleep(900)  # 15 minutes = 900 seconds
        else:
            # Single run mode
            asyncio.run(run_all_sources_once())
    except KeyboardInterrupt:
        console.print("\n⚠️  Ingestion stopped by user", style="yellow")
        sys.exit(130)


@app.command("score")
def score_command(
    batch_size: Annotated[
        int | None, typer.Option("--batch-size", "-b", help="Jobs per batch")
    ] = None,
    min_score: Annotated[
        float, typer.Option("--min-score", help="Minimum score threshold")
    ] = 0.0,
    max_concurrent: Annotated[
        int | None,
        typer.Option(
            "--max-concurrent",
            "-c",
            help="Maximum concurrent operations",
        ),
    ] = None,
    debug: Annotated[
        bool, typer.Option("--debug", help="Enable detailed scoring debug logs")
    ] = False,
    legacy: Annotated[
        bool, typer.Option("--legacy", help="Use legacy scoring system")
    ] = False,
    timeout: Annotated[
        int,
        typer.Option(
            "--timeout",
            help="Operation timeout in seconds; 0 = no timeout (default). The old "
            "1800 s cap killed long backlogs mid-flight and the operator "
            "already has Stop in the UI, so no wall-clock is enforced "
            "unless explicitly requested.",
        ),
    ] = 0,
    keys_file: Annotated[
        str | None, typer.Option("--keys", "-k", help="Path to keys JSON file")
    ] = None,
    endless: Annotated[
        bool, typer.Option("--endless", help="Run indefinitely (no timeout)")
    ] = False,
    delete_below: Annotated[
        float | None,
        typer.Option(
            "--delete-below",
            help="Immediately delete jobs with match_score below this threshold after scoring",
        ),
    ] = None,
    rescore_all: Annotated[
        bool,
        typer.Option(
            "--rescore-all",
            help="T-311: bypass the unified_score IS NULL skip and rescore everything",
        ),
    ] = False,
    user_id: Annotated[
        str | None,
        typer.Option(
            "--user-id",
            help=(
                "Email of target user; loads "
                "config/profiles/{email}.toml. MT-01: read-only "
                "(profile selection only). Score writes still hit "
                "job_listings until MT-04 flips them to job_scores."
            ),
        ),
    ] = None,
    one_pass: Annotated[
        bool,
        typer.Option(
            "--one-pass",
            help=(
                "MT-803: drain one batch then exit instead of looping "
                "forever inside the proc. The supervisor's 5-min cadence "
                "(api/supervisor.py:_DEFAULT_INTERVALS) re-launches the "
                "proc, so each tick yields exactly one drain cycle and "
                "the inner-poll-cap stops firing as a band-aid for the "
                "long-running daemon. Default False keeps the legacy "
                "loop-forever behaviour for direct CLI calls."
            ),
        ),
    ] = False,
) -> None:
    """Score unscored job listings.

    Ticket 210 removed the resilience subsystem (circuit breaker, health
    scoring, DB key rotation). Ticket 220 reintroduces a single-retry
    OpenRouter backend. Until then this command uses the in-flow circuit
    breaker and a fixed concurrency semaphore.
    """
    # MT-03: thread the (possibly-defaulted) user_id into the loader.
    _settings_user = user_id or _default_user_id()
    settings = get_settings_for_user(_settings_user)
    if batch_size is None:
        batch_size = settings.scoring.batch_size
    # Default concurrency to settings if not provided via CLI
    if max_concurrent is None:
        max_concurrent = settings.scoring.concurrent_requests

    # Override keys file path if provided
    if keys_file:
        settings.keys.json_path = keys_file
        settings.keys.source = "json"
        console.print(f"🔑 Using custom keys file: {keys_file}", style="green")

    # Show configuration — user_settings.json (written by the web UI's
    # Settings page) wins over env/settings.toml so this banner matches what
    # the backend will actually call.
    try:
        from core.settings_store import load_user_settings

        _user = load_user_settings() or {}
    except Exception:
        _user = {}
    _eff_model = (
        _user.get("model_default")
        or settings.openrouter.model_default
        or settings.llm.model
    )
    _eff_base = _user.get("base_url") or settings.llm.base_url
    console.print(
        f"-> score config · model={_eff_model} · base={_eff_base} · "
        f"temp={settings.llm.temperature} · max_tokens={settings.llm.max_tokens} · "
        f"keys={settings.keys.source}:{settings.keys.json_path}",
        highlight=False,
    )

    if debug:
        logging.getLogger().setLevel(logging.DEBUG)
        console.print(
            "🪲 Debug mode enabled: verbose scoring logs will be shown", style="magenta"
        )

    if legacy:
        # Use legacy scoring system
        console.print(
            f"-> score · mode=legacy · batch={batch_size} · min_score={min_score}",
            highlight=False,
        )

        try:
            scoring_task = score_jobs(
                batch_size=batch_size,
                min_score=min_score,
                one_pass=one_pass,
                max_concurrent=max_concurrent,
                use_resilience=False,  # Explicitly use legacy mode
                delete_below_match=delete_below,
                debug=debug,
                rescore_all=rescore_all,
                user_id=user_id,
            )

            if endless or timeout <= 0:
                console.print(
                    "▶️ Endless mode: running without timeout (Ctrl+C to stop)",
                    style="yellow",
                )
                asyncio.run(scoring_task)
            else:
                asyncio.run(asyncio.wait_for(scoring_task, timeout=timeout))
                console.print("✅ Legacy scoring completed successfully", style="green")

        except TimeoutError:
            console.print(
                f"❌ Scoring operation timed out after {timeout} seconds", style="red"
            )
            sys.exit(1)
        except KeyboardInterrupt:
            console.print("\n⚠️  Scoring cancelled by user", style="yellow")
            sys.exit(130)
        except Exception as e:
            logger.error("Legacy scoring failed", error=str(e), exc_info=True)
            console.print(f"❌ Error in legacy scoring: {e}", style="red")
            sys.exit(1)
    else:
        # Ticket 210: resilience system removed. Fall through to the legacy
        # scoring path with the same batch/concurrency settings.
        console.print(
            f"-> score · batch={batch_size} · min_score={min_score} · "
            f"max_concurrent={max_concurrent}",
            highlight=False,
        )

        try:
            scoring_task = score_jobs(
                batch_size=batch_size,
                min_score=min_score,
                one_pass=one_pass,
                max_concurrent=max_concurrent,
                use_resilience=False,
                delete_below_match=delete_below,
                debug=debug,
                rescore_all=rescore_all,
                user_id=user_id,
            )

            if endless or timeout <= 0:
                console.print(
                    "▶️ Endless mode: running without timeout (Ctrl+C to stop)",
                    style="yellow",
                )
                asyncio.run(scoring_task)
            else:
                asyncio.run(asyncio.wait_for(scoring_task, timeout=timeout))
                console.print("✅ Scoring completed successfully", style="green")

        except TimeoutError:
            console.print(
                f"❌ Scoring operation timed out after {timeout} seconds", style="red"
            )
            sys.exit(1)
        except KeyboardInterrupt:
            console.print("\n⚠️  Scoring cancelled by user", style="yellow")
            sys.exit(130)
        except Exception as e:
            logger.error("Scoring failed", error=str(e), exc_info=True)
            console.print(f"❌ Error in scoring: {e}", style="red")
            sys.exit(1)


@app.command("list-jobs")
def list_jobs(
    limit: int = typer.Option(10, help="Maximum number of jobs to list"),
    scored_only: bool = typer.Option(False, help="Show only scored jobs"),
    sort_by: str = typer.Option("id", help="Sort by field (id, score, date)"),
) -> None:
    """
    List jobs in the database.
    """
    console.print(
        Panel.fit(
            f"Listing {limit} jobs",
            title="HireEx",
            border_style="blue",
        ),
    )

    # Run the query
    try:
        from core.db.engine import get_session
        from core.db.models import JobListing

        async def _list_jobs():
            async with get_session() as session:
                query = select(JobListing).order_by(JobListing.id.desc()).limit(limit)
                if scored_only:
                    query = query.where(JobListing.unified_score.isnot(None))

                result = await session.execute(query)
                jobs = result.scalars().all()

                table = Table(show_header=True, header_style="bold magenta")
                table.add_column("ID")
                table.add_column("Title")
                table.add_column("Company")
                table.add_column("Score")
                table.add_column("Status")

                for job in jobs:
                    score = (
                        f"{job.unified_score:.1f}"
                        if job.unified_score is not None
                        else "N/A"
                    )
                    table.add_row(
                        str(job.id),
                        job.role_title,
                        job.company_title,
                        score,
                        job.application_status.value,
                    )

                console.print(table)
                return len(jobs)

        count = asyncio.run(_list_jobs())
        console.print(f"✅ Listed {count} jobs", style="green")
    except Exception as e:
        console.print(f"❌ Error listing jobs: {e}", style="red")
        sys.exit(1)


@app.command("db-manage")
def db_manage_command(
    action: str = typer.Argument(..., help="Action: stats, reset-locks, unlock-jobs"),
    minutes: int = typer.Option(15, help="Minutes threshold for stuck locks"),
) -> None:
    """Manage database state and locks."""
    console.print(
        Panel.fit(
            f"Managing database: {action}",
            title="HireEx DB Management",
            border_style="cyan",
        ),
    )

    try:
        from sqlalchemy import text

        from core.db.engine import get_session

        async def _manage_db() -> int:
            if action == "stats":
                async with get_session() as session:
                    # Job statistics
                    result = await session.execute(
                        text("SELECT COUNT(*) FROM job_listings")
                    )
                    total_jobs = result.scalar_one()

                    result = await session.execute(
                        text(
                            "SELECT COUNT(*) FROM job_listings WHERE match_score IS NULL"
                        )
                    )
                    unscored_jobs = result.scalar_one()

                    result = await session.execute(
                        text(
                            "SELECT COUNT(*) FROM job_listings WHERE match_score IS NULL AND is_being_scored = true"
                        )
                    )
                    locked_jobs = result.scalar_one()

                    result = await session.execute(
                        text(
                            "SELECT COUNT(*) FROM job_listings WHERE match_score IS NOT NULL"
                        )
                    )
                    scored_jobs = result.scalar_one()

                    table = Table(show_header=True, header_style="bold cyan")
                    table.add_column("Metric")
                    table.add_column("Count")

                    table.add_row("Total Jobs", str(total_jobs))
                    table.add_row("Unscored Jobs", str(unscored_jobs))
                    table.add_row("Locked Jobs", str(locked_jobs))
                    table.add_row("Scored Jobs", str(scored_jobs))
                    table.add_row(
                        "Available for Scoring", str(unscored_jobs - locked_jobs)
                    )

                    console.print(table)

            elif action == "reset-locks":
                async with get_session() as session:
                    result = await session.execute(
                        text(
                            """
                        UPDATE job_listings
                        SET is_being_scored = false
                        WHERE match_score IS NULL AND is_being_scored = true
                        """,
                        )
                    )
                    await session.commit()
                    console.print(
                        f"✅ Reset locks for {result.rowcount} jobs", style="green"
                    )

            elif action == "unlock-jobs":
                async with get_session() as session:
                    # Unlock jobs that have been locked for more than specified minutes
                    result = await session.execute(
                        text(
                            f"""
                        UPDATE job_listings
                        SET is_being_scored = false
                        WHERE is_being_scored = true
                          AND updated_at < NOW() - INTERVAL '{minutes} minutes'
                        """,
                        )
                    )
                    await session.commit()
                    console.print(
                        f"✅ Unlocked {result.rowcount} stuck jobs (locked for >{minutes} min)",
                        style="green",
                    )

            else:
                console.print(
                    f"❌ Unknown action: {action}. Use: stats, reset-locks, unlock-jobs",
                    style="red",
                )
                return 1

            return 0

        result = asyncio.run(_manage_db())
        if result != 0:
            sys.exit(result)

    except Exception as e:
        console.print(f"❌ Error managing database: {e}", style="red")
        sys.exit(1)


@app.command("update")
def update_command(
    batch_size: int = typer.Option(200, help="Number of jobs to check in one batch"),
    days_old: int | None = typer.Option(
        7, help="Check jobs older than N days (None = check all)"
    ),
    check_all: bool = typer.Option(
        False, "--check-all", help="Check all jobs regardless of score"
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Don't actually delete anything"
    ),
    concurrency: int = typer.Option(5, help="Number of concurrent job checks"),
    min_score: float | None = typer.Option(
        None, "--min-score", help="Only check jobs with match_score >= this value"
    ),
) -> None:
    """
    Update job listings by removing unpublished ones from LinkedIn.
    """
    console.print(
        Panel.fit(
            f"Updating job listings (batch_size: {batch_size}, days_old: {days_old}, min_score: {min_score}, dry_run: {dry_run})",
            title="HireEx Update",
            border_style="yellow",
        ),
    )

    try:
        # Run the update flow
        results = asyncio.run(
            update_jobs(
                source="linkedin",
                batch_size=batch_size,
                days_old=days_old,
                check_all=check_all,
                dry_run=dry_run,
                min_score=min_score,
                concurrency=concurrency,
            ),
        )

        # Display results
        table = Table(show_header=True, header_style="bold yellow")
        table.add_column("Metric")
        table.add_column("Count")

        table.add_row("Jobs Checked", str(results["checked"]))
        table.add_row("Unpublished Jobs", str(results["unpublished"]))
        table.add_row("Jobs Deleted", str(results["deleted"]))
        table.add_row("Errors", str(results["errors"]))

        console.print(table)

        if dry_run and results["unpublished"] > 0:
            console.print(
                f"ℹ️  DRY RUN: Would have deleted {results['unpublished']} unpublished jobs",
                style="yellow",
            )

        console.print("✅ Update complete", style="green")

    except Exception as e:
        console.print(f"❌ Error updating jobs: {e}", style="red")
        sys.exit(1)


@app.command("verify")
def verify_command(
    batch_size: Annotated[
        int, typer.Option("--batch-size", "-b", help="Rows per cycle")
    ] = 50,
    max_concurrent: Annotated[
        int,
        typer.Option(
            "--max-concurrent",
            "-c",
            help="Max concurrent HTTP checks",
        ),
    ] = 8,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Log intended actions without writing to DB",
        ),
    ] = False,
    endless: Annotated[
        bool,
        typer.Option(
            "--endless",
            help="Loop cycles until SIGTERM",
        ),
    ] = False,
    interval: Annotated[
        int,
        typer.Option(
            "--interval",
            help="Seconds between cycles when --endless",
        ),
    ] = 1800,
) -> None:
    """Re-verify open job postings; archive rows whose URL returns 404
    or whose content signals the role has been filled / closed.
    """
    console.print(
        f"-> verify · batch={batch_size} · max_concurrent={max_concurrent} · "
        f"dry_run={dry_run} · endless={endless}"
        + (f" · interval={interval}s" if endless else ""),
        highlight=False,
    )

    async def _run_once() -> dict:
        return await verify_jobs(
            batch_size=batch_size,
            max_concurrent=max_concurrent,
            dry_run=dry_run,
        )

    async def _run_endless() -> None:
        while True:
            try:
                stats = await _run_once()
                console.print(
                    f"v verify cycle · "
                    f"checked={stats.get('checked', 0)} "
                    f"verified={stats.get('verified', 0)} "
                    f"404={stats.get('closed_404', 0)} "
                    f"closed={stats.get('closed_content', 0)} "
                    f"errors={stats.get('errors', 0)} "
                    f"wall_ms={stats.get('wall_ms', 0)}",
                    highlight=False,
                )
            except Exception as exc:
                logger.error("Verify cycle failed", error=str(exc), exc_info=True)
                console.print(f"! verify cycle failed: {exc}", style="red")
            console.print(
                f"(sleeping {interval}s before next verify cycle)",
                style="dim",
            )
            await asyncio.sleep(interval)

    try:
        if endless:
            console.print("▶️ Endless mode: press Ctrl+C to stop", style="yellow")
            asyncio.run(_run_endless())
        else:
            stats = asyncio.run(_run_once())
            console.print("✅ Verify complete:", style="green")
            for k in (
                "checked",
                "verified",
                "closed_404",
                "closed_content",
                "errors",
                "skipped_dry",
                "wall_ms",
            ):
                console.print(f"   • {k}: {stats.get(k, 0)}")
    except KeyboardInterrupt:
        console.print("\n⚠️  Verify cancelled by user", style="yellow")
        sys.exit(130)
    except Exception as exc:
        logger.error("Verify failed", error=str(exc), exc_info=True)
        console.print(f"❌ Verify failed: {exc}", style="red")
        sys.exit(1)


@app.command("prefilter")
def prefilter_command(
    action: Annotated[str, typer.Argument(help="Action: sweep")] = "sweep",
    threshold: Annotated[
        float,
        typer.Option(
            "--threshold",
            "-t",
            help="Prefilter relevance threshold (0.0-1.0)",
        ),
    ] = 0.45,
    limit: Annotated[
        int,
        typer.Option(
            "--limit",
            "-l",
            help="Maximum number of jobs to process",
        ),
    ] = 500,
    days_back: Annotated[
        int,
        typer.Option(
            "--days-back",
            "-d",
            help="Only process jobs from last N days",
        ),
    ] = 30,
    batch_size: Annotated[
        int,
        typer.Option(
            "--batch-size",
            "-b",
            help="Number of jobs to process in each batch",
        ),
    ] = 20,
    dry_run: Annotated[
        bool,
        typer.Option(
            "--dry-run",
            help="Only log decisions without making database changes",
        ),
    ] = False,
) -> None:
    """
    Apply LLM prefiltering to existing jobs.

    Sweeps existing jobs in job_listings table and moves irrelevant ones
    to filtered_jobs table based on LLM relevance assessment.
    """
    if action != "sweep":
        console.print(
            f"❌ Unknown action: {action}. Only 'sweep' is supported.", style="red"
        )
        sys.exit(1)

    console.print(
        Panel.fit(
            f"Prefilter Sweep\n"
            f"Threshold: {threshold}\n"
            f"Limit: {limit} jobs\n"
            f"Days back: {days_back}\n"
            f"Batch size: {batch_size}\n"
            f"Dry run: {'Yes' if dry_run else 'No'}",
            title="HireEx Prefilter",
            border_style="blue",
        ),
    )

    if dry_run:
        console.print("🔍 DRY RUN - No database changes will be made", style="yellow")

    try:
        from flows.prefilter import prefilter_sweep

        result = asyncio.run(
            prefilter_sweep(
                threshold=threshold,
                limit=limit,
                days_back=days_back,
                batch_size=batch_size,
                dry_run=dry_run,
            )
        )

        # Display results
        console.print("✅ Prefilter sweep complete:", style="green")
        console.print(f"   • Relevant jobs: {result.get('relevant', 0)}")
        console.print(f"   • Filtered jobs: {result.get('filtered', 0)}")
        console.print(f"   • Failed jobs: {result.get('failed', 0)}")
        console.print(f"   • Total processed: {result.get('total_processed', 0)}")

        if dry_run and result.get("filtered", 0) > 0:
            console.print(
                f"ℹ️  DRY RUN: Would have moved {result['filtered']} jobs to filtered_jobs table",
                style="yellow",
            )
        elif result.get("filtered", 0) > 0:
            console.print(
                f"📁 Moved {result['filtered']} irrelevant jobs to filtered_jobs table",
                style="blue",
            )

    except Exception as e:
        console.print(f"❌ Error running prefilter sweep: {e}", style="red")
        logger.error("Prefilter sweep failed", error=str(e), exc_info=True)
        sys.exit(1)


@app.command("restore-error-jobs")
def restore_error_jobs_command(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Only show what would be done")
    ] = True,
    execute: Annotated[
        bool, typer.Option("--execute", help="Actually perform the restoration")
    ] = False,
) -> None:
    """
    Restore jobs that were incorrectly filtered due to LLM errors.

    This command finds jobs in filtered_jobs table that have error messages
    in their ai_model_reasoning field and moves them back to job_listings
    for re-processing.
    """
    console.print(
        Panel.fit(
            f"Restore Error Jobs\n"
            f"Mode: {'DRY RUN' if not execute else 'EXECUTE'}\n"
            f"Action: Find and restore jobs with LLM errors",
            title="HireEx Error Recovery",
            border_style="yellow" if not execute else "red",
        ),
    )

    # Determine actual dry_run mode
    actual_dry_run = not execute

    if actual_dry_run:
        console.print("🔍 DRY RUN - Will only show what would be done", style="yellow")
        console.print(
            "Use --execute to actually perform the restoration", style="yellow"
        )
    else:
        console.print("⚠️  EXECUTE MODE - Will actually restore jobs", style="red")
        if not typer.confirm("Are you sure you want to proceed?"):
            console.print("Aborted.", style="yellow")
            return

    try:
        from scripts.restore_error_jobs import restore_error_jobs

        result = asyncio.run(restore_error_jobs(dry_run=actual_dry_run))

        # Display results
        console.print("✅ Error job restoration complete:", style="green")
        console.print(f"   • Total error jobs found: {result.get('total_found', 0)}")
        console.print(f"   • Successfully restored: {result.get('restored', 0)}")
        console.print(f"   • Failed to restore: {result.get('failed', 0)}")

        if actual_dry_run and result.get("total_found", 0) > 0:
            console.print(
                f"ℹ️  DRY RUN: Would have restored {result['restored']} jobs to job_listings table",
                style="yellow",
            )
            console.print(
                "Use --execute to actually perform the restoration", style="yellow"
            )
        elif result.get("restored", 0) > 0:
            console.print(
                f"📁 Restored {result['restored']} jobs to job_listings table for re-processing",
                style="blue",
            )

        if result.get("total_found", 0) == 0:
            console.print(
                "🎉 No error jobs found - all jobs were processed correctly!",
                style="green",
            )

    except Exception as e:
        console.print(f"❌ Error running error job restoration: {e}", style="red")
        logger.error("Error job restoration failed", error=str(e), exc_info=True)
        sys.exit(1)


@app.command("prefilter-stats")
def prefilter_stats_command() -> None:
    """
    Show prefilter statistics and distribution.
    """
    console.print(
        Panel.fit(
            "Prefilter Statistics\nShows distribution of prefilter scores",
            title="HireEx Prefilter Stats",
            border_style="blue",
        ),
    )

    try:
        import asyncio

        from sqlalchemy import text

        from core.db.engine import get_session

        async def get_prefilter_stats():
            async with get_session() as session:
                # Job listings stats
                result = await session.execute(
                    text("""
                    SELECT
                        COUNT(*) as total_jobs,
                        COUNT(prefilter_match_score) as prefiltered_jobs,
                        COUNT(*) - COUNT(prefilter_match_score) as unprocessed_jobs,
                        AVG(prefilter_match_score) as avg_score,
                        MIN(prefilter_match_score) as min_score,
                        MAX(prefilter_match_score) as max_score
                    FROM job_listings
                """)
                )

                job_stats = result.fetchone()

                # Filtered jobs stats
                result = await session.execute(
                    text("""
                    SELECT
                        COUNT(*) as total_filtered,
                        AVG(prefilter_match_score) as avg_filtered_score,
                        MIN(prefilter_match_score) as min_filtered_score,
                        MAX(prefilter_match_score) as max_filtered_score
                    FROM filtered_jobs
                    WHERE prefilter_match_score IS NOT NULL
                """)
                )

                filtered_stats = result.fetchone()

                # Score distribution in job_listings
                result = await session.execute(
                    text("""
                    SELECT
                        CASE
                            WHEN prefilter_match_score >= 0.8 THEN '0.8-1.0 (High)'
                            WHEN prefilter_match_score >= 0.6 THEN '0.6-0.8 (Good)'
                            WHEN prefilter_match_score >= 0.4 THEN '0.4-0.6 (Medium)'
                            WHEN prefilter_match_score >= 0.2 THEN '0.2-0.4 (Low)'
                            ELSE '0.0-0.2 (Very Low)'
                        END as score_range,
                        COUNT(*) as count
                    FROM job_listings
                    WHERE prefilter_match_score IS NOT NULL
                    GROUP BY 1
                    ORDER BY MIN(prefilter_match_score) DESC
                """)
                )

                distribution = result.fetchall()

                return job_stats, filtered_stats, distribution

        job_stats, filtered_stats, distribution = asyncio.run(get_prefilter_stats())

        # Display job listings stats
        console.print("📊 Job Listings Statistics:", style="bold blue")
        console.print(f"   • Total jobs: {job_stats[0]:,}")
        console.print(f"   • Prefiltered jobs: {job_stats[1]:,}")
        console.print(f"   • Unprocessed jobs: {job_stats[2]:,}")

        if job_stats[1] > 0:  # If we have prefiltered jobs
            console.print(f"   • Average score: {job_stats[3]:.3f}")
            console.print(f"   • Score range: {job_stats[4]:.3f} - {job_stats[5]:.3f}")

        # Display filtered jobs stats
        console.print("\n📊 Filtered Jobs Statistics:", style="bold red")
        console.print(f"   • Total filtered: {filtered_stats[0]:,}")

        if filtered_stats[0] > 0 and filtered_stats[1] is not None:
            console.print(f"   • Average filtered score: {filtered_stats[1]:.3f}")
            console.print(
                f"   • Filtered score range: {filtered_stats[2]:.3f} - {filtered_stats[3]:.3f}"
            )

        # Display score distribution
        if distribution:
            console.print("\n📈 Score Distribution (Job Listings):", style="bold green")
            for score_range, count in distribution:
                console.print(f"   • {score_range}: {count:,} jobs")

        # Calculate processing progress
        if job_stats[0] > 0:
            processed_pct = (job_stats[1] / job_stats[0]) * 100
            console.print(f"\n✅ Processing Progress: {processed_pct:.1f}% complete")

            if job_stats[2] > 0:
                console.print(f"🔄 Remaining to process: {job_stats[2]:,} jobs")

    except Exception as e:
        console.print(f"❌ Error getting prefilter stats: {e}", style="red")
        logger.error("Prefilter stats failed", error=str(e), exc_info=True)
        sys.exit(1)


@app.command("shuffle")
def shuffle_queries_command() -> None:
    """
    Shuffle search queries in the configuration file.

    Randomizes the order of search queries in config/search_queries.toml
    to help with search result diversity and rate limiting.
    """
    console.print(
        Panel.fit(
            "Shuffling search queries in config/search_queries.toml",
            title="HireEx Shuffle",
            border_style="green",
        ),
    )

    try:
        from pathlib import Path
        import random
        import re

        # Path to the config file
        config_file = Path("config/search_queries.toml")

        if not config_file.exists():
            console.print(f"❌ Config file not found: {config_file}", style="red")
            sys.exit(1)

        # Read the file
        content = config_file.read_text()

        # Split content into lines for better processing
        lines = content.split("\n")

        # Separate header from query sections
        header_lines = []
        query_sections = []

        current_section = []
        in_header = True

        for line in lines:
            if in_header and (
                line.strip().startswith("[[search_queries]]")
                or line.strip().startswith("# [[search_queries]]")
            ):
                in_header = False
                current_section = [line]
            elif in_header:
                header_lines.append(line)
            else:
                current_section.append(line)
                # Check if this is the end of a section (next section starts)
                if (
                    line.strip().startswith("[[search_queries]]")
                    or line.strip().startswith("# [[search_queries]]")
                ) and len(current_section) > 1:
                    # Remove the current line from current_section since it starts the next section
                    current_section.pop()
                    if current_section:  # Only add non-empty sections
                        query_sections.append(current_section)
                    current_section = [line]

        # Handle the last section if it exists
        if current_section:
            query_sections.append(current_section)

        # Clean up header by removing excessive trailing newlines
        while header_lines and header_lines[-1].strip() == "":
            header_lines.pop()
        # Add back at most one newline at the end of header
        if header_lines:
            header_lines.append("")

        # Separate active and commented sections
        active_sections = []
        commented_sections = []

        for section in query_sections:
            # Clean up the section by removing excessive trailing newlines
            cleaned_section = section[:]
            while cleaned_section and cleaned_section[-1].strip() == "":
                cleaned_section.pop()
            # Add back at most one newline at the end
            if cleaned_section:
                cleaned_section.append("")

            # Check if it's a commented section (contains # [[search_queries]])
            section_content = "\n".join(cleaned_section)
            if "# [[search_queries]]" in section_content:
                commented_sections.append(cleaned_section)
            else:
                active_sections.append(cleaned_section)

        # Shuffle only the active sections
        if active_sections:
            random.shuffle(active_sections)

        # Reconstruct the file
        result_lines = header_lines
        if header_lines and header_lines[-1].strip() != "":
            result_lines.append("")  # Add empty line after header if needed

        # Add shuffled active sections with max 2 newlines between them
        for i, section in enumerate(active_sections):
            result_lines.extend(section)
            # Only add spacing if not the last section and section doesn't already end with multiple newlines
            if i < len(active_sections) - 1:
                # Check if section already has spacing at the end
                section_ends_with_newlines = 0
                for j in range(len(result_lines) - 1, -1, -1):
                    if result_lines[j].strip() == "":
                        section_ends_with_newlines += 1
                    else:
                        break
                # Add only the missing newlines to reach max 2
                missing_newlines = 2 - section_ends_with_newlines
                for _ in range(max(0, missing_newlines)):
                    result_lines.append("")

        # Add commented sections at the end with proper spacing
        if commented_sections and active_sections:
            # Check current spacing before commented sections
            current_newlines = 0
            for j in range(len(result_lines) - 1, -1, -1):
                if result_lines[j].strip() == "":
                    current_newlines += 1
                else:
                    break
            # Add only the missing newlines to reach 2
            missing_newlines = 2 - current_newlines
            for _ in range(max(0, missing_newlines)):
                result_lines.append("")

        for i, section in enumerate(commented_sections):
            result_lines.extend(section)
            # Only add spacing if not the last section
            if i < len(commented_sections) - 1:
                # Check if section already has spacing at the end
                section_ends_with_newlines = 0
                for j in range(len(result_lines) - 1, -1, -1):
                    if result_lines[j].strip() == "":
                        section_ends_with_newlines += 1
                    else:
                        break
                # Add only the missing newlines to reach max 2
                missing_newlines = 2 - section_ends_with_newlines
                for _ in range(max(0, missing_newlines)):
                    result_lines.append("")

        # Clean up excessive newlines at the end
        while result_lines and result_lines[-1].strip() == "":
            result_lines.pop()

        # Join back into content with final newline
        result = "\n".join(result_lines) + "\n"

        # Write back to file
        config_file.write_text(result)

        # Show results
        console.print("✅ Search queries shuffled successfully!", style="green")
        console.print(f"   • Active queries shuffled: {len(active_sections)}")
        console.print(f"   • Commented queries preserved: {len(commented_sections)}")
        console.print(f"   • File updated: {config_file}")

        # Show a few examples of the new order
        if len(active_sections) > 0:
            console.print("\n📋 New query order (first 3):", style="dim")
            for i, section in enumerate(active_sections[:3]):
                # Find the keywords line in this section
                section_content = "\n".join(section)
                keywords_match = re.search(r'keywords = "(.*?)"', section_content)
                if keywords_match:
                    console.print(f"   {i + 1}. {keywords_match.group(1)}", style="dim")

    except Exception as e:
        console.print(f"❌ Error shuffling queries: {e}", style="red")
        logger.error("Shuffle queries failed", error=str(e), exc_info=True)
        sys.exit(1)


@app.command("clean-duplicates")
def clean_duplicates_command(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Only show what would be done")
    ] = True,
    execute: Annotated[
        bool, typer.Option("--execute", help="Actually perform the cleanup")
    ] = False,
) -> None:
    """
    Clean up duplicate jobs between job_listings and filtered_jobs tables.

    This command finds jobs that exist in both tables and removes them from job_listings,
    keeping only the version in filtered_jobs.
    """
    console.print(
        Panel.fit(
            f"Clean Duplicates\n"
            f"Mode: {'DRY RUN' if not execute else 'EXECUTE'}\n"
            f"Action: Remove duplicates between job_listings and filtered_jobs",
            title="HireEx Cleanup",
            border_style="yellow" if not execute else "red",
        ),
    )

    # Determine actual dry_run mode
    actual_dry_run = not execute

    if actual_dry_run:
        console.print("🔍 DRY RUN - Will only show what would be done", style="yellow")
        console.print("Use --execute to actually perform the cleanup", style="yellow")
    else:
        console.print("⚠️  EXECUTE MODE - Will actually remove duplicates", style="red")
        if not typer.confirm("Are you sure you want to proceed?"):
            console.print("Aborted.", style="yellow")
            return

    try:
        import asyncio

        from sqlalchemy import text

        from core.db.engine import get_session

        async def clean_duplicates(dry_run: bool = True):
            async with get_session() as session:
                # Find jobs that exist in both tables (by source + external_id)
                result = await session.execute(
                    text("""
                    SELECT
                        jl.id as job_id,
                        jl.role_title,
                        jl.company_title,
                        jl.source,
                        jl.external_id
                    FROM job_listings jl
                    INNER JOIN filtered_jobs fj
                        ON jl.source = fj.source
                        AND jl.external_id = fj.external_id
                    ORDER BY jl.created_at DESC
                """)
                )

                duplicates = result.fetchall()

                if len(duplicates) == 0:
                    return {"duplicates_found": 0, "duplicates_removed": 0}

                # Show sample duplicates
                for _i, dup in enumerate(duplicates[:5]):
                    pass

                if len(duplicates) > 5:
                    pass

                removed_count = 0

                if not dry_run:
                    # Remove duplicates from job_listings
                    for dup in duplicates:
                        try:
                            await session.execute(
                                text("""
                                DELETE FROM job_listings
                                WHERE id = :job_id
                            """),
                                {"job_id": dup[0]},
                            )
                            removed_count += 1

                            if removed_count % 10 == 0:
                                pass

                        except Exception:
                            pass

                    await session.commit()
                else:
                    pass

                return {
                    "duplicates_found": len(duplicates),
                    "duplicates_removed": removed_count,
                }

        result = asyncio.run(clean_duplicates(dry_run=actual_dry_run))

        # Display results
        console.print("✅ Duplicate cleanup complete:", style="green")
        console.print(f"   • Duplicates found: {result.get('duplicates_found', 0)}")
        console.print(f"   • Duplicates removed: {result.get('duplicates_removed', 0)}")

        if actual_dry_run and result.get("duplicates_found", 0) > 0:
            console.print(
                f"ℹ️  DRY RUN: Would have removed {result['duplicates_found']} duplicate jobs",
                style="yellow",
            )
            console.print(
                "Use --execute to actually perform the cleanup", style="yellow"
            )
        elif result.get("duplicates_removed", 0) > 0:
            console.print(
                f"🗑️  Removed {result['duplicates_removed']} duplicate jobs from job_listings",
                style="blue",
            )

        if result.get("duplicates_found", 0) == 0:
            console.print("🎉 No duplicates found - database is clean!", style="green")

    except Exception as e:
        console.print(f"❌ Error cleaning duplicates: {e}", style="red")
        logger.error("Duplicate cleanup failed", error=str(e), exc_info=True)
        sys.exit(1)


def _parse_since(raw: str) -> "timedelta":
    """Parse a ``--since`` string like ``30d`` or ``12h`` into a ``timedelta``."""
    from datetime import timedelta

    if not raw or len(raw) < 2:
        raise typer.BadParameter("--since must look like '30d' or '12h'")
    unit = raw[-1].lower()
    try:
        amount = int(raw[:-1])
    except ValueError as exc:
        raise typer.BadParameter(f"--since value {raw!r} is not an int+unit") from exc
    if unit == "d":
        return timedelta(days=amount)
    if unit == "h":
        return timedelta(hours=amount)
    raise typer.BadParameter(f"--since unit {unit!r} not supported; use 'd' or 'h'")


@app.command("eval")
def eval_command(
    since: Annotated[
        str | None,
        typer.Option(
            "--since",
            help="Restrict to rows labeled within this window, e.g. '30d' or '12h'.",
        ),
    ] = None,
    model_override: Annotated[
        str | None,
        typer.Option(
            "--model",
            help="Override OpenRouter model for this run (e.g. inclusionai/ling-2.6-flash:free).",
        ),
    ] = None,
    json_out: Annotated[
        Path | None,
        typer.Option(
            "--json-out",
            help="Also write the structured eval result to this path.",
        ),
    ] = None,
    max_concurrent: Annotated[
        int,
        typer.Option(
            "--concurrent",
            help="Maximum concurrent scoring calls.",
        ),
    ] = 5,
) -> None:
    """Run a regression eval against user-labeled jobs.

    Pulls rows from ``job_listings`` where ``user_action IS NOT NULL``,
    rescores them with the current prompt, and prints N, MAE, agreement,
    a 3x3 confusion matrix, and the top-10 disagreements. v1 is
    single-user (``job_listings`` only); the multi-user ``job_scores``
    path is deferred.
    """
    from core.eval.report import render
    from core.eval.runner import run_eval

    since_td = _parse_since(since) if since else None

    console.print(
        Panel.fit(
            "Running eval on user-labeled jobs...",
            title="HireEx Eval",
            border_style="blue",
        ),
    )

    try:
        result = asyncio.run(
            run_eval(
                since=since_td,
                model_override=model_override,
                max_concurrent=max_concurrent,
            )
        )
    except KeyboardInterrupt:
        console.print("\n⚠️  Eval cancelled by user", style="yellow")
        sys.exit(130)
    except Exception as exc:
        logger.error("Eval failed", error=str(exc), exc_info=True)
        console.print(f"❌ Eval failed: {exc}", style="red")
        sys.exit(1)

    render(result, json_out=json_out)


def main() -> None:
    """Main entry point with proper error handling."""
    try:
        app()
    except KeyboardInterrupt:
        console.print("\n⚠️  Application interrupted by user", style="yellow")
        sys.exit(130)
    except Exception as e:
        logger.error("Application error", error=str(e), exc_info=True)
        console.print(f"❌ Critical error: {e}", style="red")
        sys.exit(1)


if __name__ == "__main__":
    main()
