.PHONY: help up down build restart logs ps db-create db-adopt-legacy migrate test-integration \
        test-integration-stellar stellar-up \
        backend-shell backend-logs backend-lint backend-format backend-test backend-migrate backend-migrate-create \
        web-shell web-logs web-lint web-format web-type-check \
        up-local-db db-shell db-reset redis-cli \
        install install-backend install-web dev agents

COMPOSE = docker compose
# Network mode for mode-aware targets (D-59): local | demo | testnet. Each has its own
# database (agentic_bay_<mode>) and Redis DB index; backend/.env.<mode> is layered on .env.
MODE ?= local
REDIS_DB_local = 0
REDIS_DB_demo = 1
REDIS_DB_testnet = 2
REDIS_DB = $(REDIS_DB_$(MODE))
MODE_ENV = MODE=$(MODE) REDIS_DB=$(REDIS_DB)
COMPOSE_LOCAL_DB = $(COMPOSE) --profile local-db
BACKEND = $(COMPOSE) exec backend
WEB     = $(COMPOSE) exec web

# ── Help ──────────────────────────────────────────────────────────────────────

help: ## Show this help message
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-30s\033[0m %s\n", $$1, $$2}' | sort

# ── Docker Compose ────────────────────────────────────────────────────────────

up: ## Start all services for MODE (default local): make up MODE=demo
	$(MODE_ENV) $(COMPOSE) up -d

up-local-db: ## Start the optional local Postgres container
	$(COMPOSE_LOCAL_DB) up -d postgres

up-build: ## Build and start all services
	$(COMPOSE) up -d --build

down: ## Stop all services
	$(COMPOSE) down

down-v: ## Stop all services and remove volumes
	$(COMPOSE) down -v

build: ## Build all Docker images
	$(COMPOSE) build

restart: ## Restart all services
	$(COMPOSE) restart

logs: ## Tail logs for all services
	$(COMPOSE) logs -f

ps: ## Show running containers
	$(COMPOSE) ps

# ── Backend ───────────────────────────────────────────────────────────────────

backend-shell: ## Open a shell in the backend container
	$(BACKEND) bash

backend-logs: ## Tail backend logs
	$(COMPOSE) logs -f backend

backend-lint: ## Run ruff lint and the import contracts on backend
	$(BACKEND) uv run ruff check .
	$(BACKEND) uv run lint-imports

backend-lint-fix: ## Run ruff lint with auto-fix on backend
	$(BACKEND) uv run ruff check --fix .

backend-format: ## Format backend code with ruff
	$(BACKEND) uv run ruff format .

backend-format-check: ## Check backend formatting without applying
	$(BACKEND) uv run ruff format --check .

backend-typecheck: ## Run mypy type checking on backend
	$(BACKEND) uv run mypy app

backend-test: ## Run backend tests
	$(BACKEND) uv run pytest -v

test-integration: ## Run the integration suite on real Postgres + Redis (agentic_bay_test, Redis DB 15)
	@$(COMPOSE_LOCAL_DB) up -d postgres redis
	@$(MAKE) --no-print-directory db-create MODE=test
	cd backend && TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/agentic_bay_test \
		TEST_REDIS_URL=redis://localhost:6379/15 uv run pytest tests_integration -v

stellar-up: ## Start the private Stellar network (quickstart: Horizon + friendbot on :8000)
	@$(COMPOSE_LOCAL_DB) --profile stellar up -d stellar

test-integration-stellar: stellar-up ## The integration suite with real Stellar (LOCAL quickstart), Arc and Solana simulated
	@$(COMPOSE_LOCAL_DB) up -d postgres redis
	@$(MAKE) --no-print-directory db-create MODE=test
	cd backend && STELLAR_LOCAL_HORIZON=true \
		TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/agentic_bay_test \
		TEST_REDIS_URL=redis://localhost:6379/15 uv run pytest tests_integration -v

backend-test-cov: ## Run backend tests with coverage report
	$(BACKEND) uv run pytest --cov=app --cov-report=term-missing -v

backend-migrate: ## Run pending Alembic migrations
	$(BACKEND) uv run alembic upgrade head

backend-migrate-down: ## Rollback last Alembic migration
	$(BACKEND) uv run alembic downgrade -1

backend-migrate-create: ## Create a new Alembic migration (use: make backend-migrate-create MSG="your message")
	$(BACKEND) uv run alembic revision --autogenerate -m "$(MSG)"

backend-migrate-history: ## Show Alembic migration history
	$(BACKEND) uv run alembic history --verbose

backend-migrate-current: ## Show current Alembic revision
	$(BACKEND) uv run alembic current

# ── Web ───────────────────────────────────────────────────────────────────────

web-shell: ## Open a shell in the web container
	$(WEB) sh

web-logs: ## Tail web logs
	$(COMPOSE) logs -f web

web-lint: ## Run ESLint on web
	$(WEB) npm run lint

web-lint-fix: ## Run ESLint with auto-fix on web
	$(WEB) npm run lint:fix

web-format: ## Format web code with Prettier
	$(WEB) npm run format

web-format-check: ## Check web formatting without applying
	$(WEB) npm run format:check

web-type-check: ## Run TypeScript type check on web
	$(WEB) npm run type-check

# ── Database ──────────────────────────────────────────────────────────────────

db-shell: ## Open a psql shell on the MODE database
	$(COMPOSE_LOCAL_DB) exec postgres psql -U postgres -d agentic_bay_$(MODE)

db-create: ## Create the database for MODE if missing: make db-create MODE=demo
	@$(COMPOSE_LOCAL_DB) exec -T postgres psql -U postgres -tAc "SELECT 1 FROM pg_database WHERE datname='agentic_bay_$(MODE)'" | grep -q 1 \
		&& echo "agentic_bay_$(MODE) exists" \
		|| $(COMPOSE_LOCAL_DB) exec -T postgres psql -U postgres -c "CREATE DATABASE agentic_bay_$(MODE);"

db-adopt-legacy: ## One-off: rename the old dev database agentic_bay to agentic_bay_local
	$(COMPOSE_LOCAL_DB) exec -T postgres psql -U postgres -c "ALTER DATABASE agentic_bay RENAME TO agentic_bay_local;"

migrate: ## Run migrations for MODE from the host (uses backend/.env + backend/.env.MODE)
	cd backend && ENV_MODE=$(MODE) uv run alembic upgrade head

db-reset: ## Drop and recreate the MODE database (destructive!)
	$(COMPOSE_LOCAL_DB) exec postgres psql -U postgres -c "DROP DATABASE IF EXISTS agentic_bay_$(MODE);"
	$(COMPOSE_LOCAL_DB) exec postgres psql -U postgres -c "CREATE DATABASE agentic_bay_$(MODE);"
	$(MAKE) migrate MODE=$(MODE)

redis-cli: ## Open a redis-cli shell
	$(COMPOSE) exec redis redis-cli

# ── Local Dev (no Docker) ────────────────────────────────────────────────────

install-backend: ## Install backend dependencies locally with uv
	cd backend && uv pip install --system -e ".[dev]"

install-web: ## Install web dependencies locally
	cd web && npm install

install: install-backend install-web ## Install all dependencies locally

# MODE is passed on only when you set it, so launch.sh keeps its own default (demo).
dev: ## Run the backend (:8080) and web (:3000) together: make dev MODE=testnet (default demo)
	$(if $(filter-out file,$(origin MODE)),MODE=$(MODE) )./launch.sh

agents: ## Run the example service agents on ports 7001-7003: make agents AGENTS="research"
	./examples/service-agents/launch.sh $(AGENTS)

lint: backend-lint web-lint ## Run lint on both backend and web

format: backend-format web-format ## Format both backend and web

# ── CI shortcuts ──────────────────────────────────────────────────────────────

ci-backend: ## Run full backend CI checks (lint, format, typecheck, test) locally
	cd backend && uv run ruff check . && uv run lint-imports && uv run ruff format --check . && uv run mypy app && uv run pytest -v

ci-web: ## Run full web CI checks (lint, format, typecheck) locally
	cd web && npm run lint && npm run format:check && npm run type-check
