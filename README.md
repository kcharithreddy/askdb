# AskDB: a text-to-SQL agent

Ask a question about a database in plain English. AskDB finds the relevant tables, writes **read-only SQL**,
checks it, runs it, repairs it when something goes wrong, and returns the answer, the SQL and a chart.
Every step is visible and traced.

![Answer with agent steps: the guard catches a wrong column and the repair loop fixes it](docs/img/answer-light.png)

<table><tr>
<td><img src="docs/img/line-chart.png" alt="Monthly orders line chart and table"></td>
<td><img src="docs/img/trace.png" alt="Run trace drawer"></td>
<td><img src="docs/img/answer-dark.png" alt="Dark mode"></td>
</tr></table>

## What it does

| Step | How |
|---|---|
| **Rewrite** | Follow-ups ("and only for 2025?") become standalone questions using the conversation history. |
| **Retrieve** | BM25 + dense embeddings fused with Reciprocal Rank Fusion; an adaptive cutoff keeps 3–8 tables. |
| **Link** | A schema graph adds bridge tables via an approximate Steiner tree (declared and inferred FKs). Fuzzy value matching maps "earbuds" to `products.name = 'Wireless Earbuds'`. Relative dates ("last month") become exact ranges. |
| **Generate** | One prompt: dialect rules, `CREATE TABLE` DDL with comments and sample rows, join conditions, values, dates, glossary, similar verified examples. Structured JSON output. |
| **Validate** | `sqlglot` guard: single `SELECT` only, no DDL/DML, no dangerous functions, every table and column must exist (with "did you mean" hints), blocked columns rejected, `LIMIT` enforced. |
| **Execute** | Read-only connection (`mode=ro` + `query_only` for SQLite; read-only transaction, statement timeout and `EXPLAIN` cost cap for Postgres), against a role that only has `SELECT`. |
| **Check** | Flags results that are probably wrong: empty, top-N mismatch, all-NULL columns, duplicate rows. |
| **Repair** | Up to 3 attempts, each with the exact error and the closest real columns. |
| **Answer** | One-sentence summary, a chart picked from the result shape (stat, line or bar), the table, and the SQL. Or an honest "couldn't answer reliably". |

Per-question token and time budgets, per-user rate limits, an LLM response cache (Redis), feedback (👍/👎),
and admin promotion of good answers into the few-shot library are built in.

## Quickstart

### Docker (full stack)

```bash
cp .env.example .env
```

Set `ASKDB_JWT_SECRET`, `ASKDB_ADMIN_PASSWORD` and `ANTHROPIC_API_KEY` in `.env`. To try it without a key, set
`ASKDB_LLM_PROVIDER=fake` and `ASKDB_LLM_MODEL=scripted-demo`; the four example questions then use scripted replies.

```bash
docker compose up --build -d
```

Open http://localhost:8080 and sign in as `admin@askdb.local`. The admin account is created on the first start
only; to change its password later, update `.env`, run `docker compose up -d`, then
`docker compose exec api python -m app.cli set-password admin@askdb.local`. The stack includes the API, the web UI (nginx),
a Postgres app database, a Postgres demo target with a `SELECT`-only role, and Redis. To add Prometheus
(:9090), Grafana (:3000, dashboard provisioned) and Jaeger (:16686):

```bash
docker compose --profile observability up --build -d
```

### Local development

```bash
make install
```

```bash
make api-demo
```

```bash
make web
```

`make api-demo` runs the API with the scripted LLM on :8000, and `make web` serves the UI on :5173. Use
`make api` with `ANTHROPIC_API_KEY` set for the real model. `make help` lists all commands.

### Models

| Provider | Setting | Notes |
|---|---|---|
| Anthropic (default) | `ASKDB_LLM_PROVIDER=anthropic`, `ASKDB_LLM_MODEL=claude-opus-5-5` | Structured JSON output, adaptive effort (`ASKDB_LLM_EFFORT`), server-side fallback on refusals. |
| OpenAI | `ASKDB_LLM_PROVIDER=openai` | JSON-schema response format. |
| Ollama (local, no data leaves the machine) | `ASKDB_LLM_PROVIDER=ollama`, e.g. `ASKDB_LLM_MODEL=qwen2.5-coder:14b` | Set `ASKDB_OLLAMA_URL`. |
| Scripted | `ASKDB_LLM_PROVIDER=fake` | Tests and offline demos. |

## Connect your own database

Add an entry to [`databases.yaml`](databases.yaml) and run `make index`:

```yaml
databases:
  - id: sales
    name: Sales warehouse
    dialect: postgres
    connection_env: SALES_DB_URL          # the URL lives in an env var, never in this file
    schemas: [public]
    allowed_tables: [orders, customers]   # optional allowlist
    blocked_columns: [customers.email]    # hidden from the LLM and rejected by the guard
    glossary:
      revenue: "sum of orders.amount excluding refunds"
```

Point `connection_env` at a role that only has `SELECT`. [`ops/postgres/30-grants.sql`](ops/postgres/30-grants.sql)
shows the pattern: read-only by default, a statement timeout, and column grants that leave out sensitive columns.
After a schema change, run `make index` again (or call the admin endpoint `POST /databases/{id}/index`; the
API container also does it on every start). Indexes are versioned by a hash of the schema structure, so an index
is rebuilt only when that hash changed.

With Docker Compose, put the URL in `.env` (it is passed to the API) and run `docker compose restart api`;
`databases.yaml` is mounted, so no rebuild is needed. For a Postgres running on the Docker host itself, use
`host.docker.internal` as the host name and let Postgres accept connections from Docker:

```sql
-- in psql as a superuser, on the database you want to connect
CREATE ROLE askdb_reader LOGIN PASSWORD 'choose-one';
GRANT USAGE ON SCHEMA public TO askdb_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO askdb_reader;
ALTER ROLE askdb_reader SET default_transaction_read_only = on;
ALTER SYSTEM SET listen_addresses = 'localhost,172.17.0.1';   -- 172.17.0.1 = Docker's bridge address
```

and add `host all askdb_reader 172.16.0.0/12 scram-sha-256` to `pg_hba.conf`, then restart Postgres.

## Results

**Schema retrieval** on the demo gold set (45 questions over a 12-table e-commerce database), no LLM involved:

| Retriever | recall@3 | recall@5 | selected-set recall | all gold tables selected | avg tables |
|---|---|---|---|---|---|
| BM25 | 0.848 | 0.939 | 0.893 | 0.756 | 3.16 |
| Dense (TF-IDF char n-grams) | 0.900 | 0.950 | 0.918 | 0.800 | 3.42 |
| Hybrid (RRF) | 0.918 | 0.950 | 0.924 | 0.800 | 3.36 |
| + value linking | 0.918 | 0.950 | 0.931 | 0.800 | 3.47 |
| **+ join graph** | 0.918 | 0.950 | **0.985** | **0.956** | 4.29 |

The join graph is what lifts "all gold tables selected" from 0.80 to 0.96: it adds the bridge tables that lexical
and semantic search miss (`order_items` between `returns` and `products`). CI fails if selected-set recall drops
below 0.95.

**Execution accuracy (EX)** on the demo set, Spider dev and BIRD dev is measured by `eval/run_eval.py`, with an
ablation over the presets below. The numbers are not filled in yet: they need an LLM key, and the benchmark
downloads were blocked in the environment where this was built.

```bash
python eval/run_eval.py ex --benchmark demo --ablation
```

```bash
bash eval/download_spider.sh && python eval/run_eval.py ex --benchmark spider --ablation
```

| Preset | Adds | Demo EX | Spider dev EX | BIRD dev EX |
|---|---|---|---|---|
| `baseline_full_schema` | whole schema in the prompt, one shot | – | – | – |
| `bm25` | BM25 table retrieval | – | – | – |
| `hybrid` | + dense retrieval, RRF | – | – | – |
| `hybrid_graph` | + join graph | – | – | – |
| `hybrid_graph_values` | + value linking | – | – | – |
| `full` | + guard-driven repair and result checks | – | – | – |
| `full_fewshot` | + retrieved few-shot examples | – | – | – |

Reports are written to [`eval/results/`](eval/results/) as JSON and Markdown, with repair rate, give-up rate,
latency percentiles and cost alongside EX. Details in [docs/results.md](docs/results.md).

## Security model

- **Read-only, twice over.** The SQL guard admits a single `SELECT`. Independently, the connection is read-only and
  the database role has only `SELECT`. In the compose stack the reader cannot `INSERT` even after turning off
  `default_transaction_read_only`, and cannot read `customers.email`.
- **Secrets stay out of the app.** The app database stores a reference (`connection_env`), never a URL or password.
- **Limits.** Statement timeout, `EXPLAIN` cost cap, row cap, per-question token and time budgets, per-user rate limit.
- **Prompt injection.** Data values are shown to the model as data, and nothing the model writes is executed
  without the guard. The demo data includes a review that tries an injection.
- **Auth.** JWT (HS256) with scrypt password hashing; admin-only routes for users, re-indexing and metrics.

## Observability

Prometheus metrics at `/metrics` (runs by status, repairs, tokens by model, step latency, HTTP status, feedback),
OpenTelemetry traces with one span per agent step (`askdb.run` → `askdb.step.*`), and a full step-by-step trace
of every run stored in the app database and shown in the UI.

![Grafana dashboard](docs/img/grafana.png)

## Repository layout

```
api/            FastAPI app (app/), Alembic migrations, tests
  app/agent/    state machine: rewrite, generate, check, repair, prompts
  app/retrieval BM25, embedders, RRF, adaptive cutoff
  app/schema/   introspection, schema graph, value index, date resolver, index registry
  app/sql/      guard (sqlglot) and read-only executor
  app/llm/      provider gateway (Anthropic, OpenAI, Ollama, scripted), cache, pricing
web/            React + TypeScript + Recharts UI
eval/           benchmark harness, demo gold set, Spider/BIRD download scripts, results
demo/           demo database generator and scripted LLM replies
ops/            Postgres init (roles, data, grants), Prometheus, Grafana
docs/           architecture, design decisions, results
```

## Further reading

- [docs/architecture.md](docs/architecture.md): components, state machine, data model, API
- [docs/decisions.md](docs/decisions.md): design decisions and trade-offs
- [docs/results.md](docs/results.md): evaluation method and how to reproduce
