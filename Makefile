# AskDB developer commands. `make help` lists them.
PY ?= python
.DEFAULT_GOAL := help

help:  ## List commands
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-14s %s\n", $$1, $$2}'

install:  ## Install API (editable, with dev tools) and web dependencies
	$(PY) -m pip install -e "api[dev]"
	cd web && npm ci

demo-data:  ## Regenerate the demo e-commerce database (SQLite + Postgres seed SQL)
	$(PY) demo/generate_demo.py

index:  ## Index every database in databases.yaml (schema, values, embeddings)
	cd api && $(PY) -m app.cli index

api:  ## Run the API on :8000 with reload
	cd api && $(PY) -m uvicorn app.main:app --reload --port 8000

api-demo:  ## Run the API with the scripted demo LLM (no API key needed)
	cd api && ASKDB_LLM_PROVIDER=fake ASKDB_LLM_MODEL=scripted-demo \
	  ASKDB_FAKE_LLM_SCRIPT=$(CURDIR)/demo/fake_llm_script.json $(PY) -m uvicorn app.main:app --reload --port 8000

web:  ## Run the web UI on :5173 (proxies /api to :8000)
	cd web && npm run dev

test:  ## Lint and run the API tests (Postgres tests run when ASKDB_TEST_PG_URL is set)
	cd api && ruff check app tests alembic ../eval ../demo && $(PY) -m pytest -q

migrate:  ## Apply app-database migrations
	cd api && alembic upgrade head

migration:  ## Autogenerate a migration: make migration m="add column x"
	cd api && alembic revision --autogenerate -m "$(m)"

eval-retrieval:  ## Schema-retrieval recall on the demo gold set (no LLM needed)
	$(PY) eval/run_eval.py retrieval --benchmark demo

eval-ex:  ## Execution accuracy on the demo gold set (needs an LLM key)
	$(PY) eval/run_eval.py ex --benchmark demo

eval-ablation:  ## Full ablation table on Spider dev (run eval/download_spider.sh first)
	$(PY) eval/run_eval.py ex --benchmark spider --ablation

up:  ## Start the full stack (API, web, Postgres x2, Redis)
	docker compose up --build -d

up-all:  ## Full stack plus Prometheus, Grafana and Jaeger
	docker compose --profile observability up --build -d

down:  ## Stop the stack (keeps volumes)
	docker compose --profile observability down

.PHONY: help install demo-data index api api-demo web test migrate migration eval-retrieval eval-ex eval-ablation up up-all down
