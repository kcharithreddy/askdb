# Design decisions

Each entry: what was chosen, what was given up, and why.

### 1. A fixed state machine, not a free-form tool-calling agent
**Chosen:** a deterministic pipeline (rewrite → retrieve → link → generate → validate → execute → check → repair)
where the LLM fills in specific steps.
**Given up:** the flexibility of an agent that decides for itself to look at more tables or run exploratory queries.
**Why:** every step is observable, testable with a scripted LLM, and bounded in cost and latency. Failures have a
name (guard issue, DB error, suspicious result), which makes the repair prompt precise and the metrics meaningful.

### 2. Retrieve a few tables instead of sending the whole schema
**Chosen:** hybrid retrieval with an adaptive cutoff (3–8 tables), then the join graph adds bridge tables.
**Given up:** simplicity, and some recall when retrieval misses a table.
**Why:** real schemas have hundreds of tables; a full schema costs tokens and distracts the model. The join graph
covers retrieval's typical blind spot, link tables that share no words with the question. On the demo set that
lifts "all gold tables selected" from 0.80 to 0.96 while selecting about 4.3 of 12 tables. `baseline_full_schema`
is kept as an ablation preset so the trade-off can be measured on each benchmark.

### 3. BM25 and dense retrieval, fused with RRF
**Chosen:** both, combined by rank rather than by score.
**Given up:** one more index to build.
**Why:** BM25 is strong on exact identifiers (`order_items`), embeddings on paraphrase ("bought" → `orders`).
Their scores are not comparable, and RRF needs no tuning. The adaptive cutoff uses normalised relevance, so a
question that clearly needs two tables doesn't get eight.

### 4. A TF-IDF character n-gram embedder as the fallback
**Chosen:** `bge-small` when sentence-transformers is installed, OpenAI embeddings if configured, otherwise
TF-IDF over character n-grams.
**Why:** the system must start with no model downloads and no extra API key. Character n-grams handle
identifier fragments well (`cust`, `qty`). The reported retrieval numbers use this fallback, so they are a floor.

### 5. Validate SQL with a parser, then execute read-only anyway
**Chosen:** a sqlglot guard *and* a read-only connection *and* a `SELECT`-only database role.
**Given up:** some valid but exotic SQL the guard does not accept.
**Why:** no single layer is trusted. The guard gives fast, specific feedback ("column `r.date` does not exist;
columns of `returns` are …") that powers repair; the database enforces safety even if the guard has a bug.

### 6. Repair from concrete errors, at most three times
**Chosen:** up to 3 repairs, each with the exact error and the closest real columns; then an honest give-up
showing the last SQL.
**Given up:** some answers that a fourth or fifth attempt would have found.
**Why:** most fixable errors (wrong column, missing join, dialect function) are fixed in one or two attempts.
Beyond that the model is usually guessing, and a confident wrong answer is worse than "I couldn't answer this".

### 7. Result checks that look for likely-wrong answers
**Chosen:** cheap heuristics (empty result, top-N count mismatch, all-NULL columns, duplicate rows) that trigger
one more repair, or else a visible warning.
**Why:** execution success is not correctness. These checks catch common silent errors, such as a join fan-out
duplicating rows or a date filter on the wrong column, without a second LLM judging the first.

### 8. Structured JSON output from the LLM
**Chosen:** JSON schema output (`reasoning`, `sql`) on every provider that supports it, with a tolerant parser.
**Why:** no regex scraping of code fences; the reasoning is kept in the trace for debugging.

### 9. Values and dates resolved outside the LLM
**Chosen:** a value index with fuzzy matching, and a deterministic resolver for relative dates.
**Why:** models guess spellings (`'earbuds'` vs `'Wireless Earbuds'`) and compute "last month" from a training-time
notion of today. Both are cheap to do exactly before generation.

### 10. The app database stores a reference, never a connection string
**Chosen:** `databases.yaml` names an environment variable (`connection_env`); the app DB stores only that name.
**Why:** a leak of the app database, a backup or a run trace never exposes credentials to the data.

### 11. Server-Sent Events for streaming
**Chosen:** SSE over a POST, parsed with `fetch` in the browser.
**Given up:** bidirectional messaging (WebSockets).
**Why:** the flow is one-way (steps, then a result). SSE passes through ordinary HTTP proxies (nginx needs only
`proxy_buffering off`) and needs no extra protocol.

### 12. Few-shot examples are curated, not automatic
**Chosen:** an admin promotes a run marked correct into the example library; retrieval picks the most similar
verified examples for each question.
**Why:** auto-adding every 👍 would let a wrong-but-liked answer teach the model the wrong pattern.

### 13. Self-consistency is off by default
**Chosen:** `ASKDB_N_CANDIDATES=1`; set it to 3+ to generate several candidates and vote on their results.
**Why:** it multiplies cost and latency. It is in the eval presets (`full_self_consistency`) so its gain can be
weighed per benchmark.

### 14. Known limits
- One SQL statement per question; no multi-step analysis ("compare, then explain why").
- Charts cover stat, line and bar; no maps or scatter plots.
- Value linking indexes text columns with up to 2,000 distinct values; free-text columns are not indexed.
- Only SQLite and PostgreSQL are implemented. The guard and transpiler are dialect-aware (sqlglot), so adding
  MySQL or Snowflake is mainly an executor and introspection task.
