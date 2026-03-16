SHELL := /bin/bash
.SHELLFLAGS := -c

NVM_NODE_BIN := $(HOME)/.nvm/versions/node/$(shell ls $(HOME)/.nvm/versions/node 2>/dev/null | sort -V | tail -1)/bin
export PATH := $(NVM_NODE_BIN):$(PATH)

.PHONY: help install backend-install frontend-install test lint build ci

help: ## Show available targets
	@grep -E '^[a-zA-Z_-]+:.*##' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*##"}; {printf "  %-20s %s\n", $$1, $$2}'

# -- Install targets (setup / CI) --

backend-install: ## Install backend dependencies
	cd backend && uv sync --extra connectors

frontend-install: ## Install frontend dependencies
	cd frontend && npm ci

install: backend-install frontend-install ## Install all dependencies

# -- Check targets (day-to-day) --

test: ## Run backend tests
	cd backend && uv run pytest -v

lint: ## Lint the frontend
	cd frontend && npm run lint

build: ## Build the frontend
	cd frontend && npm run build

test\:e2e: ## Run browser E2E tests (Playwright)
	cd frontend && npx playwright test

# -- CI target (clean install + all checks) --

ci: install test lint build ## Run full CI pipeline
