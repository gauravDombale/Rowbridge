# Works with the GNU Make 3.81 that ships with macOS.
.NOTPARALLEL:
.DEFAULT_GOAL := help
.PHONY: help docker setup migrate dev client lint types test test-int e2e \
	eval-data samples eval eval-live eval-check eval-check-handmade compare report hubspot-setup hubspot-reset

help:
	@echo "First run:  make setup, then make migrate, then make dev"
	@echo "Checks:     make lint, make types, make test, make test-int, make e2e"
	@echo "API client: make client"
	@echo "Evaluation: make eval, make eval-live, make eval-check, make report"

docker:
	@docker info >/dev/null 2>&1 || { \
		echo "Docker is not running. Open Docker Desktop, wait until it says it is running, and try again."; \
		exit 1; }

# Made once and never overwritten
.env:
	cp .env.example .env

setup: docker .env
	cd backend && uv sync --locked
	cd runner && uv sync --locked
	cd web && pnpm install --frozen-lockfile
	docker build --tag rowbridge-sandbox sandbox
	cd web && pnpm exec playwright install chromium

migrate: docker .env
	docker compose up --detach --wait db
	cd backend && uv run alembic upgrade head
	cd backend && uv run python -m rowbridge.db.setup

dev: docker .env
	@cd backend && uv run python scripts/dev.py

# The generator does not run on TypeScript 7, so it gets TypeScript 6 in its own environment
client: .env
	cd backend && uv run python scripts/write_openapi.py
	cd web && pnpm dlx --package=typescript@6.0.3 --package=@hey-api/openapi-ts@0.99.0 \
		openapi-ts -i ../backend/openapi.json -o lib/api

lint:
	cd backend && uv run ruff check . ../runner ../sandbox ../evals
	cd backend && uv run ruff format --check . ../runner ../sandbox ../evals
	cd web && pnpm lint

types:
	cd backend && uv run mypy rowbridge scripts migrations tests ../evals
	cd backend && uv run mypy ../runner/main.py
	cd backend && uv run mypy ../sandbox/harness.py
	cd web && pnpm types

test:
	cd backend && uv run pytest tests/unit
	cd web && pnpm test

test-int: docker
	cd backend && uv run pytest tests/integration

e2e: docker .env
	cd web && pnpm e2e

EVALS = cd backend && PYTHONPATH=.. uv run python -m

eval-data:
	$(EVALS) evals.generate

# The three demo files
samples:
	$(EVALS) scripts.make_samples

# Name matching and recorded replies. Free. Another model: make eval MODEL=openai/gpt-oss-20b
eval:
	$(EVALS) evals.run $(if $(MODEL),--model $(MODEL))

# Asks the live model for missing replies, then scores. Costs money, shows the most it can cost
# and asks first. A different limit in dollars: make eval-live LIMIT=2
eval-live:
	$(EVALS) evals.run --live $(if $(MODEL),--model $(MODEL)) $(if $(LIMIT),--limit $(LIMIT))

# Fails when results are worse than evals/results/baseline.json
eval-check:
	$(EVALS) evals.run --check

# Finds mistakes in the answer files you wrote, without running anything on them
eval-check-handmade:
	$(EVALS) evals.run --split handmade --check-answers

# The newest dev results of each model, side by side
compare:
	$(EVALS) evals.report --compare

# Publishes the newest results file, or the one named: make report FILE=evals/results/x.json
report:
	$(EVALS) evals.report $(if $(FILE),../$(FILE))

# Both ask before they change anything in your HubSpot account
hubspot-setup:
	cd backend && uv run python -m scripts.hubspot_setup

hubspot-reset:
	cd backend && uv run python -m scripts.hubspot_reset
