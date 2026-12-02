# HireEx Rebirth Makefile
# Production-ready development and deployment commands

.PHONY: help install dev all test lint format type-check security audit clean build docker up down logs shell migrate seed backup restore

# Default target
.DEFAULT_GOAL := help

# Colors for output
BLUE := \033[36m
GREEN := \033[32m
YELLOW := \033[33m
RED := \033[31m
RESET := \033[0m

# Configuration
PYTHON := python3.11
PIP := pip
DOCKER_COMPOSE := docker-compose
PROJECT_NAME := hireex-rebirth

help: ## Show this help message
	@printf "$(BLUE)HireEx Rebirth - Available Commands$(RESET)\n\n"
	@awk 'BEGIN {FS = ":.*##"} /^[a-zA-Z_-]+:.*?##/ { printf "  $(GREEN)%-20s$(RESET) %s\n", $$1, $$2 }' $(MAKEFILE_LIST)
	@printf "\n$(BLUE)Usage Examples:$(RESET)\n"
	@printf "  make install          # Install all dependencies\n"
	@printf "  make dev              # Start development server\n"
	@printf "  make test             # Run all tests\n"
	@printf "  make docker-up        # Start with Docker\n"
	@printf "\n"

# =============================================================================
# DEVELOPMENT ENVIRONMENT
# =============================================================================

install: ## Install all dependencies
	@printf "$(BLUE)Installing dependencies...$(RESET)\n"
	$(PIP) install -e ".[dev]"
	@printf "$(GREEN)Dependencies installed successfully!$(RESET)\n"

install-prod: ## Install production dependencies only
	@printf "$(BLUE)Installing production dependencies...$(RESET)\n"
	$(PIP) install -e .
	@printf "$(GREEN)Production dependencies installed!$(RESET)\n"

venv: ## Create virtual environment
	@printf "$(BLUE)Creating virtual environment...$(RESET)\n"
	$(PYTHON) -m venv venv
	@printf "$(GREEN)Virtual environment created! Activate with: source venv/bin/activate$(RESET)\n"

upgrade: ## Upgrade all dependencies
	@printf "$(BLUE)Upgrading dependencies...$(RESET)\n"
	$(PIP) install --upgrade pip
	$(PIP) install --upgrade -e ".[dev]"
	@printf "$(GREEN)Dependencies upgraded!$(RESET)\n"

# =============================================================================
# DEVELOPMENT SERVER
# =============================================================================

dev: ## Bring up the dev stack (Postgres + Redis) and run Alembic migrations
	@printf "$(BLUE)Bringing up HireEx dev stack...$(RESET)\n"
	bash scripts/dev_up.sh

all: ## Full stack (db + redis + auth + api + db-backup) in one command
	@printf "$(BLUE)Bringing up full HireEx stack (db + redis + auth + api + db-backup)...$(RESET)\n"
	bash scripts/run_all.sh

back: ## Terminal 1: backend — docker stack + alembic + FastAPI (reload) on :8000
	bash scripts/run_back.sh

# excluded-pending-rewrite: the web app (web/) and its dev script are
# removed; the front target returns with a rewrite.

stop: ## Stop docker compose stack
	docker compose down

cli: ## Start CLI interface
	@printf "$(BLUE)Starting HireEx CLI...$(RESET)\n"
	$(PYTHON) -m rebirth

ingest: ## Run job ingestion
	@printf "$(BLUE)Running job ingestion...$(RESET)\n"
	$(PYTHON) -m rebirth ingest "Python Developer" --location "Remote" --limit 25

score: ## Run job scoring
	@printf "$(BLUE)Running job scoring...$(RESET)\n"
	$(PYTHON) -m rebirth score --batch-size 10 --onepass

# =============================================================================
# TESTING AND QUALITY ASSURANCE
# =============================================================================

test: ## Run all tests
	@printf "$(BLUE)Running tests...$(RESET)\n"
	pytest -v --cov=core --cov=flows --cov=gui --cov-report=term-missing --cov-report=html

test-unit: ## Run unit tests only
	@printf "$(BLUE)Running unit tests...$(RESET)\n"
	pytest tests/unit/ -v

test-integration: ## Run integration tests only
	@printf "$(BLUE)Running integration tests...$(RESET)\n"
	pytest tests/integration/ -v

test-e2e: ## Run end-to-end tests
	@printf "$(BLUE)Running E2E tests...$(RESET)\n"
	pytest tests/test_e2e.py -v -s

test-watch: ## Run tests in watch mode
	@printf "$(BLUE)Running tests in watch mode...$(RESET)\n"
	pytest-watch -- -v --cov=core --cov=flows --cov=gui

# =============================================================================
# CODE QUALITY
# =============================================================================

lint: ## Run linter (ruff)
	@printf "$(BLUE)Running linter...$(RESET)\n"
	ruff check . --fix

format: ## Format code with black and ruff
	@printf "$(BLUE)Formatting code...$(RESET)\n"
	black .
	ruff format .
	@printf "$(GREEN)Code formatted!$(RESET)\n"

type-check: ## Run type checking with mypy
	@printf "$(BLUE)Running type checks...$(RESET)\n"
	mypy core/ flows/ gui/ --ignore-missing-imports

quality: format lint type-check ## Run all quality checks
	@printf "$(GREEN)All quality checks completed!$(RESET)\n"

security: ## Run security audit
	@printf "$(BLUE)Running security audit...$(RESET)\n"
	bandit -r core/ flows/ gui/ -f json -o security-report.json || true
	@printf "$(GREEN)Security audit completed! Check security-report.json$(RESET)\n"

audit: ## Audit dependencies for vulnerabilities
	@printf "$(BLUE)Auditing dependencies...$(RESET)\n"
	pip-audit --format=json --output=audit-report.json || true
	@printf "$(GREEN)Dependency audit completed! Check audit-report.json$(RESET)\n"

# =============================================================================
# DATABASE OPERATIONS
# =============================================================================

db-check: ## Check database connection
	@printf "$(BLUE)Checking database connection...$(RESET)\n"
	$(PYTHON) -m rebirth check-db

db-init: ## Initialize database
	@printf "$(BLUE)Initializing database...$(RESET)\n"
	$(PYTHON) scripts/init_db.py

migrate: ## Run database migrations
	@printf "$(BLUE)Running database migrations...$(RESET)\n"
	alembic upgrade head

migrate-create: ## Create new migration
	@printf "$(BLUE)Creating new migration...$(RESET)\n"
	@read -p "Migration message: " msg; \
	alembic revision --autogenerate -m "$$msg"

migrate-rollback: ## Rollback last migration
	@printf "$(YELLOW)Rolling back last migration...$(RESET)\n"
	alembic downgrade -1

seed: ## Seed database with sample data
	@printf "$(BLUE)Seeding database...$(RESET)\n"
	$(PYTHON) scripts/seed_data.py

# =============================================================================
# DOCKER OPERATIONS
# =============================================================================

docker-build: ## Build Docker image
	@printf "$(BLUE)Building Docker image...$(RESET)\n"
	docker build -t $(PROJECT_NAME):latest .
	@printf "$(GREEN)Docker image built successfully!$(RESET)\n"

docker-up: ## Start services with Docker Compose
	@printf "$(BLUE)Starting services with Docker Compose...$(RESET)\n"
	$(DOCKER_COMPOSE) up -d
	@printf "$(GREEN)Services started! Access at http://localhost:8080$(RESET)\n"

docker-down: ## Stop Docker services
	@printf "$(BLUE)Stopping Docker services...$(RESET)\n"
	$(DOCKER_COMPOSE) down
	@printf "$(GREEN)Services stopped!$(RESET)\n"

docker-logs: ## Show Docker logs
	@printf "$(BLUE)Showing Docker logs...$(RESET)\n"
	$(DOCKER_COMPOSE) logs -f

docker-shell: ## Access Docker container shell
	@printf "$(BLUE)Accessing container shell...$(RESET)\n"
	$(DOCKER_COMPOSE) exec app bash

docker-rebuild: ## Rebuild and restart Docker services
	@printf "$(BLUE)Rebuilding and restarting services...$(RESET)\n"
	$(DOCKER_COMPOSE) down
	$(DOCKER_COMPOSE) build --no-cache
	$(DOCKER_COMPOSE) up -d
	@printf "$(GREEN)Services rebuilt and restarted!$(RESET)\n"

# =============================================================================
# MONITORING AND MAINTENANCE
# =============================================================================

logs: ## Show application logs
	@printf "$(BLUE)Showing application logs...$(RESET)\n"
	tail -f logs/*.log || echo "No log files found"

stats: ## Show system statistics
	@printf "$(BLUE)System Statistics:$(RESET)\n"
	@printf "$(YELLOW)Database Stats:$(RESET)\n"
	$(PYTHON) -m rebirth db-manage stats || true
	@printf "$(YELLOW)API Key Stats:$(RESET)\n"
	$(PYTHON) -m rebirth keys stats || true

health: ## Check system health
	@printf "$(BLUE)Checking system health...$(RESET)\n"
	@printf "$(YELLOW)Database:$(RESET) "
	@$(PYTHON) -m rebirth check-db && printf "$(GREEN)✓ Healthy$(RESET)\n" || printf "$(RED)✗ Unhealthy$(RESET)\n"

monitor: ## Start monitoring dashboard
	@printf "$(BLUE)Starting monitoring dashboard...$(RESET)\n"
	@printf "$(YELLOW)Grafana:$(RESET) http://localhost:3000\n"
	@printf "$(YELLOW)Prometheus:$(RESET) http://localhost:9090\n"

# =============================================================================
# BACKUP AND RESTORE
# =============================================================================

backup: ## Create database backup
	@printf "$(BLUE)Creating database backup...$(RESET)\n"
	@timestamp=$$(date +%Y%m%d_%H%M%S); \
	$(DOCKER_COMPOSE) exec -T db pg_dump -U postgres hireex > "backups/hireex_$$timestamp.sql"
	@printf "$(GREEN)Backup created successfully!$(RESET)\n"

restore: ## Restore database from backup
	@printf "$(YELLOW)Available backups:$(RESET)\n"
	@ls -la backups/ 2>/dev/null || echo "No backups found"
	@printf "$(BLUE)Enter backup filename to restore: $(RESET)"
	@read backup; \
	if [ -f "backups/$$backup" ]; then \
		$(DOCKER_COMPOSE) exec -T db psql -U postgres -d hireex < "backups/$$backup"; \
		printf "$(GREEN)Database restored successfully!$(RESET)\n"; \
	else \
		printf "$(RED)Backup file not found!$(RESET)\n"; \
	fi

# =============================================================================
# CLEANUP
# =============================================================================

clean: ## Clean up temporary files and caches
	@printf "$(BLUE)Cleaning up...$(RESET)\n"
	find . -type f -name "*.pyc" -delete
	find . -type d -name "__pycache__" -delete
	find . -type f -name "*.log" -delete
	rm -rf .pytest_cache/
	rm -rf .mypy_cache/
	rm -rf htmlcov/
	rm -rf dist/
	rm -rf build/
	rm -rf *.egg-info/
	@printf "$(GREEN)Cleanup completed!$(RESET)\n"

clean-docker: ## Clean up Docker resources
	@printf "$(BLUE)Cleaning up Docker resources...$(RESET)\n"
	docker system prune -f
	docker volume prune -f
	@printf "$(GREEN)Docker cleanup completed!$(RESET)\n"

clean-all: clean clean-docker ## Complete cleanup
	@printf "$(GREEN)Complete cleanup finished!$(RESET)\n"

# =============================================================================
# DEPLOYMENT
# =============================================================================

deploy-staging: ## Deploy to staging environment
	@printf "$(BLUE)Deploying to staging...$(RESET)\n"
	@printf "$(YELLOW)This would deploy to staging environment$(RESET)\n"
	# Add staging deployment commands here

deploy-prod: ## Deploy to production environment
	@printf "$(BLUE)Deploying to production...$(RESET)\n"
	@printf "$(YELLOW)This would deploy to production environment$(RESET)\n"
	# Add production deployment commands here

# =============================================================================
# DEVELOPMENT UTILITIES
# =============================================================================

shell: ## Start Python shell with app context
	@printf "$(BLUE)Starting Python shell...$(RESET)\n"
	$(PYTHON) -c "from core.config import get_settings; from core.db.engine import get_session; print('HireEx shell ready!')"

notebook: ## Start Jupyter notebook
	@printf "$(BLUE)Starting Jupyter notebook...$(RESET)\n"
	jupyter notebook --ip=0.0.0.0 --port=8888 --no-browser

profile: ## Run application with profiling
	@printf "$(BLUE)Running with profiling...$(RESET)\n"
	$(PYTHON) -m cProfile -o profile.prof -m rebirth gui
	@printf "$(GREEN)Profile saved to profile.prof$(RESET)\n"

# =============================================================================
# CI/CD HELPERS
# =============================================================================

ci-install: ## Install dependencies for CI
	$(PIP) install -e ".[dev]"

ci-test: ## Run tests for CI
	pytest --cov=core --cov=flows --cov=gui --cov-report=xml --cov-report=term

ci-quality: ## Run quality checks for CI
	ruff check .
	black --check .
	mypy core/ flows/ gui/ --ignore-missing-imports

ci-security: ## Run security checks for CI
	bandit -r core/ flows/ gui/
	pip-audit