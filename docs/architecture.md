# Architecture

```
 Browser (React)  ──SSE──▶  nginx :8080  ──/api──▶  FastAPI :8000
                                                     │
              ┌──────────────────────────────────────┼─────────────────────────────┐
              │ Agent state machine (app/agent)       │                             │
              │ REWRITE → RETRIEVE → LINK → GENERATE → VALIDATE → EXECUTE → CHECK  │
              │                                ▲          │ fail        │ fail     │
              │                                └── REPAIR ◀┴─────────────┘ (≤3)     │
              │                                   ANSWER  or  GIVE_UP               │
              └──────┬───────────────┬───────────────┬──────────────┬──────────────┘
                     │               │               │              │
              Index registry     LLM gateway      SQL guard     Executor (read-only)
              (schema, values,   (Anthropic /     (sqlglot)        │
               vectors on disk)   OpenAI / Ollama,                 ▼
                                  Redis cache)              Target DBs (SQLite / Postgres,
                                                              SELECT-only role)
   App DB (Postgres or SQLite, Alembic): users, conversations, messages, runs, run_steps,
   feedback, examples, databases, eval_runs
   Prometheus /metrics · OpenTelemetry spans → Jaeger · Grafana dashboard
```

## Components

| Component | Code | Notes |
|---|---|---|
| Indexer | `app/schema/introspect.py`, `registry.py`, `cli.py index` | Introspects tables, columns, comments, PKs, FKs, row counts and sample rows. Infers missing FKs (`customer_id` → `customers.id`). Indexes distinct values of text columns (up to 2,000 per column). Embeds one document per table. Stored under `data/indexes/<db>/<schema-hash>/`. |
| Question rewriter | `app/agent/rewrite.py` | Only runs when there is history; makes the question standalone. |
| Schema retriever | `app/retrieval/hybrid.py` | BM25 over identifier-split, stemmed table documents plus cosine over embeddings, fused with RRF (k=60). Adaptive cutoff: keep the top 3, then any table whose normalised relevance is at least 0.5 × the best, up to 8. Tables with matched values are boosted. |
| Embedders | `app/retrieval/embedders.py` | `bge` (sentence-transformers, optional), `openai`, or a TF-IDF character n-gram fallback that needs no download. |
| Schema graph | `app/schema/graph.py` | networkx graph of FK edges (inferred edges cost 1.5). An approximate Steiner tree over the selected tables adds bridge tables and yields the join conditions. |
| Value linker | `app/schema/values.py` | Question n-grams matched against the value index with rapidfuzz (ratio ≥ 88). |
| Date resolver | `app/schema/values.py` | "yesterday", "last month", "this quarter", "last 30 days", "in 2025", "March 2026" → half-open ranges. |
| Prompt builder | `app/agent/prompt.py` | Sections: dialect rules, DDL of the selected tables with comments and sample rows, join conditions, values, dates, glossary, few-shot examples, previous failed attempts, question. |
| LLM gateway | `app/llm/gateway.py` | One interface over providers, JSON-schema output, retries, token and cost accounting, cache. |
| SQL guard | `app/sql/guard.py` | Parses with sqlglot. Rejects anything but one `SELECT`/`WITH`, forbidden nodes and functions, unknown or blocked tables and columns (scope-aware, so correlated subqueries work). Adds or caps `LIMIT`. |
| Executor | `app/sql/executor.py` | SQLite opened `mode=ro` with `query_only` and a progress-handler timeout. Postgres: read-only session, `statement_timeout`, `EXPLAIN` cost cap, small pool. Errors are classified (syntax, unknown name, timeout, too expensive, permission, runtime). |
| Result checker | `app/agent/check.py` | Empty result, "top 5" returning a different count, all-NULL columns, duplicate rows. One extra repair at most; otherwise the answer carries a warning. |
| Repair | `app/agent/repair.py` | Feeds back the error and the closest real columns. Up to 3 attempts. |
| Answer | `app/agent/machine.py`, `app/answer/chart.py` | Summary sentence from the LLM (rows are data, not instructions). Chart chosen from column kinds: one number → stat, time + number → line, category + number → bar. |
| Self-consistency | `app/agent/generate.py` | Optional (`ASKDB_N_CANDIDATES>1`): several candidates, executed, majority vote on the result. |

## Agent state machine

`Agent.run_iter()` yields an event per step, which `/ask` streams to the browser as Server-Sent Events
(`start`, `step`, `result`, `gave_up`, `error`, `done`). Each step is also stored in `run_steps` with its input,
output and duration, and recorded as an OpenTelemetry span.

| From | Success | Failure |
|---|---|---|
| VALIDATE | EXECUTE | REPAIR (guard issues) |
| EXECUTE | CHECK | REPAIR (classified DB error) |
| CHECK | ANSWER | REPAIR once, then ANSWER with a warning |
| REPAIR | VALIDATE | GIVE_UP after 3 repairs |
| any | | GIVE_UP when the token or time budget is exhausted |

## API

| Method | Path | Who | Purpose |
|---|---|---|---|
| POST | `/auth/login` | anyone | JWT for email and password |
| GET | `/auth/me` | user | current user |
| POST | `/auth/users` | admin | create a user |
| GET | `/databases` | user | configured target databases and index status |
| POST | `/databases/{id}/index` | admin | re-introspect and rebuild the index if the schema changed |
| GET | `/databases/{id}/schema` | user | tables, columns, FKs, glossary (blocked columns removed) |
| POST | `/ask` | user, rate limited | ask a question; SSE stream |
| GET | `/runs/{id}` | owner or admin | full trace of a run |
| POST | `/runs/{id}/feedback` | owner or admin | 👍 / 👎 with a note |
| POST | `/runs/{id}/promote` | admin | add a correct run to the few-shot library |
| GET | `/conversations`, `/conversations/{id}` | owner | history |
| GET | `/admin/metrics` | admin | aggregate success, repair and give-up rates, latency, cost |
| GET | `/healthz`, `/metrics` | anyone | health check, Prometheus |

Interactive docs at `/docs` when the API is running.

## Data model (app database)

`users`, `databases` (id, dialect, `connection_ref` = env var name, schema hash, indexed at), `conversations`,
`messages`, `runs` (question, standalone question, final SQL, status, failure, attempts, repairs, tokens, cost,
latency, the full run record and a result preview), `run_steps`, `feedback`, `examples` (verified question/SQL
pairs), `eval_runs`. Migrations live in `api/alembic/`; `init_db()` applies them at startup.
