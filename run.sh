#!/bin/bash
set -euo pipefail

# Comprehensive wrapper for HireEx Rebirth CLI commands
# Supports all operations from __main__.py with enhanced argument handling

# Colors
GREEN='\033[0;32m'; BLUE='\033[0;34m'; YELLOW='\033[1;33m'
CYAN='\033[0;36m'; RED='\033[0;31m'; MAG='\033[0;35m'; NC='\033[0m'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$SCRIPT_DIR"

print_header() {
  cat << 'EOF'
░██        ░██                                          
░██                                                     
░████████  ░██░██░████  ░███████   ░███████  ░██    ░██ 
░██    ░██ ░██░███     ░██    ░██ ░██    ░██  ░██  ░██  
░██    ░██ ░██░██      ░█████████ ░█████████   ░█████   
░██    ░██ ░██░██      ░██        ░██         ░██  ░██  
░██    ░██ ░██░██       ░███████   ░███████  ░██    ░██ 
                                                        
EOF
}

run_py() {
  ( cd "$PROJECT_ROOT" && python3 __main__.py "$@" )
}

print_usage() {
  echo -e "${YELLOW}HireEx Rebirth - AI-Powered Job Search & Evaluation Platform${NC}\n"
  echo -e "${GREEN}Usage:${NC} ./run.sh ${MAG}<command>${NC} ${CYAN}[args]${NC}\n"
  
  echo -e "${BLUE}═══ GENERAL ═══${NC}"
  echo "  ./run.sh help                           # Show this help"
  echo "  ./run.sh --help                         # Show detailed help"
  echo ""
  
  echo -e "${BLUE}═══ DATA INGESTION ═══${NC}"
  echo "  ./run.sh ingest                         # Basic ingestion with default settings"
  echo "  ./run.sh ingest \"Python Developer\"      # Search for specific role"
  echo "  ./run.sh ingest \"Python Developer\" \"Remote\"  # Role + location"
  echo "  ./run.sh ingest \"Python Developer\" --location \"Remote\" --limit 5"
  echo "  ./run.sh ingest week                    # Ingest jobs from last week"
  echo "  ./run.sh ingest week --limit 100        # Limited weekly ingestion"
  echo "  ./run.sh ingest day --limit 50          # Daily ingestion"
  echo "  ./run.sh ingest month --limit 200       # Monthly ingestion"
  echo "  ./run.sh ingest all                     # Ingest all configured queries"
  echo "  ./run.sh ingest all --limit 500         # Limited all ingestion"
  echo "  ./run.sh ingest early --limit 25        # Early/recent jobs only"
  echo "  ./run.sh ingest default                 # Continuous ingestion (day, prefilter, limit 200, 15min intervals)"
  echo "  ./run.sh ingest --source indeed --query \"AI Developer\" --location \"Israel\" --limit 100"
  echo "  ./run.sh ingest --source indeed --limit 50"
  echo "  ./run.sh ingest week --prefilter --prefilter-threshold 0.6 --limit 100"
  echo "  ./run.sh ingest --endless               # Continuous ingestion mode"
  echo ""
  
  echo -e "${BLUE}═══ AI SCORING ═══${NC}"
  echo "  ./run.sh score                          # Score unscored jobs"
  echo "  ./run.sh score --count 50               # Score specific number of jobs"
  echo "  ./run.sh score --onepass                # Single pass scoring"
  echo "  ./run.sh score --one-pass               # Single pass scoring (alias)"
  echo "  ./run.sh score --batch-size 5 --onepass"
  echo "  ./run.sh score --parallel-jobs 2 --batch-size 10 --one-pass"
  echo "  ./run.sh score --endless                # Continuous scoring"
  echo "  ./run.sh score --endless -k config/keys.json"
  echo "  ./run.sh score --keys config/keys.json --batch-size 1 --onepass"
  echo "  ./run.sh score --delete-below 30        # Delete jobs with match_score < 30"
  echo "  ./run.sh score --debug                   # Verbose scoring logs (job snippets & reasoning)"
  echo "  ./run.sh score --legacy                 # Use legacy scoring system"
  echo ""
  
  echo -e "${BLUE}═══ PREFILTERING ═══${NC}"
  echo "  ./run.sh prefilter --help               # Prefilter help"
  echo "  ./run.sh prefilter -t 0.45 -l 500       # Threshold 0.45, limit 500"
  echo "  ./run.sh prefilter --threshold 0.6 --limit 200 --dry-run"
  echo "  ./run.sh prefilter-stats                # Show prefilter statistics"
  echo ""
  
  echo -e "${BLUE}═══ DATABASE & SYSTEM CHECKS ═══${NC}"
  echo "  ./run.sh check-db                       # Database connectivity check"
  echo "  ./run.sh check-dns                      # DNS resolution check"
  echo "  ./run.sh health-check                   # Comprehensive health check"
  echo "  ./run.sh db-manage stats                # Database statistics"
  echo "  ./run.sh db-manage reset-locks          # Reset job locks"
  echo "  ./run.sh db-manage unlock-jobs          # Unlock stuck jobs"
  echo "  ./run.sh db-drop                        # Purge job_listings & filtered_jobs tables"
  echo "  ./run.sh keys stats                     # API key statistics"
  echo "  ./run.sh keys release-stuck             # Release stuck keys"
  echo "  ./run.sh keys reset-usage               # Reset key usage counters"
  echo "  ./run.sh restore-error-jobs --execute   # Restore jobs with LLM errors"
  echo "  ./run.sh clean-duplicates --execute     # Clean duplicate jobs"
  echo ""
  
  echo -e "${BLUE}═══ USER INTERFACES ═══${NC}"
  echo "  ./run.sh gui                            # Launch web dashboard"
  echo "  ./run.sh gui --host 0.0.0.0 --port 8080 --reload"
  echo "  ./run.sh api                            # Alias for gui"
  echo ""
  
  echo -e "${BLUE}═══ JOB MANAGEMENT ═══${NC}"
  echo "  ./run.sh update                         # Update job statuses"
  echo "  ./run.sh update --help                  # Update command help"
  echo "  ./run.sh update --check-all             # Check all jobs"
  echo "  ./run.sh update --min-score 70          # Only check high-scoring jobs"
  echo "  ./run.sh update --check-all --days-old 7"
  echo "  ./run.sh update --min-score 50 --check-all"
  echo "  ./run.sh list-jobs                      # List recent jobs"
  echo "  ./run.sh list-jobs --scored-only --limit 20"
  echo ""
  
  echo -e "${BLUE}═══ SYSTEM MAINTENANCE ═══${NC}"
  echo "  ./run.sh migrate-resilience             # Run resilience system migration"
  echo "  ./run.sh backup                         # Create full database backup"
  echo ""
  
  echo -e "${CYAN}Examples:${NC}"
  echo "  ${GREEN}# Quick start - ingest and score Python jobs${NC}"
  echo "  ./run.sh ingest \"Senior Python Developer\" \"Remote\" --limit 20"
  echo "  ./run.sh score --batch-size 5"
  echo ""
  echo "  ${GREEN}# Continuous operation${NC}"
  echo "  ./run.sh ingest default &              # Continuous daily ingestion with prefiltering"
  echo "  ./run.sh ingest --endless &"
  echo "  ./run.sh score --endless"
  echo ""
  echo "  ${GREEN}# System maintenance${NC}"
  echo "  ./run.sh health-check"
  echo "  ./run.sh db-manage stats"
  echo "  ./run.sh keys stats"
}

# Enhanced argument parsing for complex commands
parse_ingest_args() {
  local args=()
  local query=""
  local location=""
  local has_positional=false

  # Handle time period shortcuts as first argument
  if [[ $# -gt 0 ]] && [[ "$1" =~ ^(day|week|month|all|early|24h|7d|30d|default)$ ]]; then
    if [[ "$1" == "default" ]]; then
      # Special handling for default continuous mode
      args+=("--time" "day" "--prefilter" "--limit" "200")
      shift
      has_positional=true
    else
      args+=("--time" "$1")
      shift
      has_positional=true
    fi
  elif [[ $# -gt 0 ]] && [[ "$1" != --* ]]; then
    # First non-option argument is query
    query="$1"
    shift
    has_positional=true

    # Second non-option argument is location
    if [[ $# -gt 0 ]] && [[ "$1" != --* ]]; then
      location="$1"
      shift
    fi
  fi
  
  # Add query and location if provided
  if [[ -n "$query" ]]; then
    args+=("$query")
  fi
  if [[ -n "$location" ]]; then
    args+=("--location" "$location")
  fi
  
  # Add remaining arguments
  args+=("$@")
  
  echo "${args[@]+"${args[@]}"}"
}

parse_score_args() {
  local args=()
  
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --count)
        # Convert --count to --batch-size for compatibility
        args+=("--batch-size" "$2")
        shift 2
        ;;
      --onepass|--one-pass)
        # Note: The actual scoring command doesn't have onepass, but we can simulate it
        # by setting a reasonable batch size and not using endless mode
        args+=("--batch-size" "50")
        shift
        ;;
      --parallel-jobs)
        # Convert to --max-concurrent
        args+=("--max-concurrent" "$2")
        shift 2
        ;;
      -k)
        # Short form for --keys
        args+=("--keys" "$2")
        shift 2
        ;;
      *)
        args+=("$1")
        shift
        ;;
    esac
  done
  
  echo "${args[@]+"${args[@]}"}"
}

# Main execution
print_header
echo -e "${CYAN}Project root:${NC} $PROJECT_ROOT"
echo -e "${CYAN}Python:${NC} $(python3 --version 2>/dev/null || echo 'Not found')"
echo ""

cmd="${1:-}"; shift || true

case "${cmd}" in
  ""|help|-h|--help)
    if [[ "${1:-}" == "--help" ]] || [[ "${cmd}" == "--help" ]]; then
      run_py --help
    else
      print_usage
    fi
    exit 0
    ;;

  # Enhanced ingestion with argument parsing
  ingest)
    # Special handling for continuous default mode
    if [[ "${1:-}" == "default" ]]; then
      echo -e "${YELLOW}Starting continuous ingestion mode (day, prefilter, limit 200, 15min intervals)${NC}"
      echo -e "${CYAN}Press Ctrl+C to stop${NC}"
      echo ""

      iteration=1
      while true; do
        echo -e "${BLUE}═══ Iteration $iteration ═══${NC} $(date)"
        echo -e "${GREEN}Running:${NC} python3 -m rebirth ingest --time day --prefilter --limit 200"

        if run_py ingest --time day --prefilter --limit 200; then
          echo -e "${GREEN}✓ Iteration $iteration completed successfully${NC}"
        else
          echo -e "${RED}✗ Iteration $iteration failed${NC}"
        fi

        echo -e "${CYAN}Sleeping for 15 minutes...${NC}"
        sleep 900
        echo ""
        ((iteration++))
      done
    else
      parsed_args=($(parse_ingest_args "$@"))
      echo -e "${GREEN}Running:${NC} python3 -m rebirth ingest ${parsed_args[*]}"
      run_py ingest "${parsed_args[@]}"
    fi
    ;;

  # Enhanced scoring with argument parsing  
  score)
    parsed_args=($(parse_score_args "$@"))
    echo -e "${GREEN}Running:${NC} python3 -m rebirth score ${parsed_args[*]}"
    run_py score "${parsed_args[@]}"
    ;;

  # Prefilter with enhanced argument handling
  prefilter)
    if [[ "${1:-}" == "--help" ]]; then
      run_py prefilter --help
    else
      # Convert short flags to long form
      args=()
      while [[ $# -gt 0 ]]; do
        case "$1" in
          -t)
            args+=("--threshold" "$2")
            shift 2
            ;;
          -l)
            args+=("--limit" "$2") 
            shift 2
            ;;
          *)
            args+=("$1")
            shift
            ;;
        esac
      done
      
      # Default action is sweep
      if [[ ${#args[@]} -eq 0 ]] || [[ "${args[0]}" == --* ]]; then
        args=("sweep" "${args[@]}")
      fi
      
      echo -e "${GREEN}Running:${NC} python3 -m rebirth prefilter ${args[*]}"
      run_py prefilter "${args[@]}"
    fi
    ;;

  # Aliases for convenience/compatibility
  api)
    echo -e "${GREEN}Running:${NC} python3 -m rebirth gui $*"
    run_py gui "$@"
    ;;

  # Database drop command
  db-drop)
    echo -e "${YELLOW}WARNING: This will purge job_listings and filtered_jobs tables!${NC}"
    echo -e "${RED}This action cannot be undone. OpenRouter keys will be preserved.${NC}"
    read -p "Are you sure? Type 'yes' to confirm: " confirm
    if [[ "$confirm" == "yes" ]]; then
      echo -e "${GREEN}Purging job tables...${NC}"
      python3 - <<'PY'
import asyncio
from core.db.engine import get_session
from sqlalchemy import text

async def purge_tables():
    async with get_session() as session:
        await session.execute(text('DELETE FROM job_listings'))
        await session.execute(text('DELETE FROM filtered_jobs'))
        await session.commit()
        print('✓ Tables purged successfully')

asyncio.run(purge_tables())
PY
    else
      echo -e "${CYAN}Operation cancelled${NC}"
    fi
    ;;

  # Database backup command
  backup)
    echo -e "${GREEN}Creating full database backup...${NC}"
    mkdir -p backups
    backup_file="backups/backup_$(date +%Y%m%d_%H%M%S).sql"
    echo -e "${CYAN}Backup file: ${backup_file}${NC}"

    # Resolve database URL: prefer environment variable, fallback to parsing .env
    DB_URL="${HIREEX_DATABASE__URL:-}"
    if [[ -z "$DB_URL" && -f .env ]]; then
      # Extract value from .env without sourcing arbitrary variables
      DB_URL=$(grep -E '^HIREEX_DATABASE__URL=' .env | sed -E 's/^HIREEX_DATABASE__URL=//')
      # Trim surrounding quotes if present
      DB_URL=${DB_URL%\"}
      DB_URL=${DB_URL#\"}
    fi

    if [[ -z "$DB_URL" ]]; then
      echo -e "${RED}No HIREEX_DATABASE__URL found in env or .env${NC}"
      echo -e "${YELLOW}Set it to your cloud pooler DSN or local DSN and retry.${NC}"
      exit 1
    fi

    # Convert async driver URL to libpq URL for pg_dump
    DB_URL_PG="${DB_URL//postgresql+asyncpg:\/\//postgresql:\/\/}"
    # Mask password for display without relying on complex parameter expansion
    safe_dsn=$(printf "%s" "$DB_URL_PG" | sed -E 's#(postgresql://[^:]+:)[^@]+(@.*)#\1***\2#')
    echo -e "${CYAN}Using DSN for backup (driver normalized):${NC} ${safe_dsn}"

    if pg_dump "$DB_URL_PG" > "$backup_file"; then
      echo -e "${GREEN}✓ Backup completed successfully${NC}"
      echo -e "${CYAN}File: $(pwd)/${backup_file}${NC}"
      echo -e "${CYAN}Size: $(du -h "$backup_file" | cut -f1)${NC}"
    else
      echo -e "${RED}✗ Backup failed${NC}"
      exit 1
    fi
    ;;

  # Direct Typer subcommands from __main__.py
  check-db|check-dns|update|gui|health-check|migrate-resilience|list-jobs|keys|db-manage|restore-error-jobs|prefilter-stats|clean-duplicates)
    echo -e "${GREEN}Running:${NC} python3 -m rebirth ${cmd} $*"
    run_py "${cmd}" "$@"
    ;;

  # Pass-through for any other commands
  *)
    echo -e "${GREEN}Running:${NC} python3 -m rebirth ${cmd} $*"
    run_py "${cmd}" "$@"
    ;;
esac
