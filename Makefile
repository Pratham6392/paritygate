# ParityGate — every day-to-day operation is a make target. Run `make help`.
SHELL := /bin/bash
PYTHON_SYSTEM ?= python3
VENV := .venv
PY := $(VENV)/bin/python
RPS ?= 20
COHORT ?= all
DURATION ?= 0
SEED ?=
BASE ?= origin/main

.DEFAULT_GOAL := help
.PHONY: help setup build-v2 up down restart-v2 status logs traffic dashboard check next \
        test test-py test-rust ci-guardrails rotate-tool-config bench reset clean

help: ## Show this help
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-18s\033[0m %s\n", $$1, $$2}'

$(VENV)/.installed: requirements.txt
	$(PYTHON_SYSTEM) -m venv $(VENV)
	$(PY) -m pip install -q -r requirements.txt
	@touch $@

setup: $(VENV)/.installed build-v2 ## Create the venv, install deps, build v2

build-v2: ## Build the Rust service (release)
	cargo build --release --manifest-path v2_rust/Cargo.toml

up: $(VENV)/.installed ## Start mock upstream, v1, v2 and the proxy
	$(PY) -m tools.devctl up
	@echo "Dashboard: http://127.0.0.1:8000/dashboard"

down: ## Stop every service
	$(PY) -m tools.devctl down

restart-v2: build-v2 ## Rebuild and restart only v2 (the outer-loop step)
	$(PY) -m tools.devctl restart v2

status: ## Show service status
	$(PY) -m tools.devctl status

logs: ## Tail all service logs
	$(PY) -m tools.devctl logs

traffic: ## Send live traffic (RPS=20 COHORT=all|casual|power DURATION=0 SEED=)
	$(PY) -m traffic.generator --rps $(RPS) --cohort $(COHORT) --duration $(DURATION) $(if $(SEED),--seed $(SEED))

dashboard: ## Open the live parity dashboard
	open http://127.0.0.1:8000/dashboard 2>/dev/null || xdg-open http://127.0.0.1:8000/dashboard

check: ## Inner loop: diff v1 vs v2 on every golden case (<1s, needs `make up`)
	$(PY) -m tools.check_parity

next: ## Outer loop: print the top fingerprint as an agent brief
	$(PY) -m tools.next_fingerprint

test: test-py test-rust ## Run all tests

test-py: $(VENV)/.installed ## Python tests (v1 stages, golden, verifier)
	$(PY) -m pytest

test-rust: ## Rust tests (v2 against the golden cases)
	cargo test --release --manifest-path v2_rust/Cargo.toml

ci-guardrails: ## Run the CI ratchet locally (BASE=origin/main)
	$(PY) ci/check_locked_golden.py --base $(BASE)
	$(PY) ci/check_dual_change.py --base $(BASE)

rotate-tool-config: ## Rotate the web_search description (catches hardcoding)
	@curl -sf -X POST http://127.0.0.1:8003/internal/tool-config/rotate && echo

bench: ## Benchmark v1 vs v2 latency/CPU on the live endpoint
	$(PY) -m tools.bench

reset: ## Clear parity history and the billing ledger (services keep running)
	@curl -sf -X POST http://127.0.0.1:8000/api/reset >/dev/null && echo "parity history cleared" || echo "proxy not running"

clean: down ## Stop services and delete local data, logs and build output
	rm -rf .run data v2_rust/target
