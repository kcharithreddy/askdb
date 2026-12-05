# Evaluation

`eval/run_eval.py` measures two things:

- **Schema retrieval** (`retrieval` mode, no LLM): did the retriever select the tables the gold SQL uses?
- **Execution accuracy** (`ex` mode): does the predicted SQL return the same rows as the gold SQL? The comparison
  is BIRD's official one, `set(predicted rows) == set(gold rows)`. Runs also report table recall, repair rate,
  give-up rate, p50/p95 latency and cost per question.

Evaluation runs use the agent with the eval defaults: no summary step, no automatic `LIMIT`, up to 100,000 rows
and a 30 s statement timeout, so results are not truncated before comparison.

## Benchmarks

| Benchmark | Questions | Get it |
|---|---|---|
| `demo` | 45 hand-written gold questions (15 easy, 15 medium, 15 hard) over the 12-table demo database, plus 12 separate few-shot examples | in the repo: `eval/data/demo_dev.json` |
| `spider` | Spider 1.0 dev (1,034 questions, 20 databases); few-shot examples come from train | `bash eval/download_spider.sh` |
| `bird` | BIRD dev (1,534 questions, 11 databases), with its `evidence` hints and column description CSVs | `bash eval/download_bird.sh` |

The demo questions use a fixed "today" of 2026-12-10 so relative dates are reproducible.

## Schema retrieval: demo set

Embedder `tfidf-char` (the no-download fallback), cutoff min 3 / max 8 tables / relevance ≥ 0.5 × best.

| Retriever | recall@3 | recall@5 | selected-set recall | all gold tables selected | avg tables selected |
|---|---|---|---|---|---|
| BM25 | 0.848 | 0.939 | 0.893 | 0.756 | 3.16 |
| Dense | 0.900 | 0.950 | 0.918 | 0.800 | 3.42 |
| Hybrid (RRF) | 0.918 | 0.950 | 0.924 | 0.800 | 3.36 |
| Hybrid + values | 0.918 | 0.950 | 0.931 | 0.800 | 3.47 |
| Hybrid + values + join graph | 0.918 | 0.950 | **0.985** | **0.956** | 4.29 |

Source: [`eval/results/demo-retrieval-20261205-163616.md`](../eval/results/demo-retrieval-20261205-163616.md).

Reading it:
- Hybrid beats either retriever alone at the top of the ranking (recall@3 0.918 vs 0.848 / 0.900).
- The join graph matters most: the gold SQL often goes through a table the question never mentions
  (`order_items` between `returns` and `products`). Adding bridge tables raises "every gold table selected"
  from 0.80 to 0.96 at a cost of about one extra table per prompt.
- The minimum of 3 tables was tuned on this set (it was 2). Since tuning and measuring on the same 45 questions
  flatters the result, it should be re-checked on Spider and BIRD.

## Execution accuracy

Not measured yet: it needs an LLM key, and the Spider and BIRD downloads were blocked in the environment where
the project was built. To produce the table:

```bash
export ANTHROPIC_API_KEY=...
```

```bash
python eval/run_eval.py ex --benchmark demo --ablation
```

```bash
bash eval/download_spider.sh && python eval/run_eval.py ex --benchmark spider --ablation --workers 8
```

```bash
bash eval/download_bird.sh && python eval/run_eval.py ex --benchmark bird --ablation --workers 8
```

`--limit N` runs a fixed subset (the first N questions) for a cheaper check, `--preset NAME` a single
configuration, `--provider`/`--model` another model, and `--save-db` also stores the metrics in the app
database's `eval_runs` table. LLM responses are cached, so re-running a report costs nothing; pass `--no-cache`
to measure fresh.

The ablation presets each add one feature to the previous one:

| Preset | Retrieval | Join graph | Values | Repair + checks | Few-shot | Candidates |
|---|---|---|---|---|---|---|
| `baseline_full_schema` | none (whole schema) | | | | | 1 |
| `bm25` | BM25 | | | | | 1 |
| `hybrid` | BM25 + dense | | | | | 1 |
| `hybrid_graph` | BM25 + dense | ✓ | | | | 1 |
| `hybrid_graph_values` | BM25 + dense | ✓ | ✓ | | | 1 |
| `full` | BM25 + dense | ✓ | ✓ | ✓ | | 1 |
| `full_fewshot` | BM25 + dense | ✓ | ✓ | ✓ | ✓ | 1 |
| `full_self_consistency` (not in `--ablation`) | BM25 + dense | ✓ | ✓ | ✓ | ✓ | 3, voted |

## Regression gates in CI

- Every push: retrieval on the demo set must keep selected-set recall ≥ 0.95.
- On pushes to `main`, when the repository has an `ANTHROPIC_API_KEY` secret: EX on the first 20 demo questions
  with `full_fewshot` must stay ≥ 0.75. The reports are uploaded as a build artifact.

The test suite also checks the harness itself: gold SQL scored against itself gives EX = 1.0, and wrong SQL gives 0.
