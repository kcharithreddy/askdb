"""AskDB evaluation harness.

Two modes:

  retrieval   No LLM needed. For every question, the gold tables are read from the gold SQL;
              reports table recall@k and the recall / size of the final table set for each
              retrieval configuration.

  ex          Runs the full agent and compares the result of its SQL with the gold SQL's
              result (execution accuracy, BIRD-style: set of result rows must match).
              Also reports repair rate, give-up rate, latency p50/p95 and cost per question.

Benchmarks: demo (bundled), spider (eval/download_spider.sh), bird (eval/download_bird.sh).

Examples (from the repo root):
  python eval/run_eval.py retrieval --benchmark demo
  python eval/run_eval.py ex --benchmark demo --preset full
  python eval/run_eval.py ex --benchmark bird --limit 100 --ablation      # every preset
  python eval/run_eval.py ex --benchmark spider --provider ollama --model qwen2.5-coder:7b
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
import statistics
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
os.environ.setdefault("ASKDB_INDEX_DIR", str(ROOT / "data" / "eval_indexes"))
os.environ.setdefault("ASKDB_EMBEDDER", "auto")

import sqlglot  # noqa: E402
from sqlglot import exp  # noqa: E402

from app.agent.examples import ExampleIndex  # noqa: E402
from app.agent.machine import Agent, AgentConfig  # noqa: E402
from app.schema.connection import TargetConfig  # noqa: E402
from app.schema.registry import Registry  # noqa: E402

RESULTS = ROOT / "eval" / "results"
DATA = ROOT / "eval" / "data"

# ---------------------------------------------------------------------------- presets
# Each preset is the previous one plus one feature, so the table reads as an ablation.
PRESETS: dict[str, dict] = {
    "baseline_full_schema": dict(retrieval_mode="none", use_join_graph=False, use_value_linking=False,
                                 use_few_shot=False, use_repair=False, use_result_check=False),
    "bm25": dict(retrieval_mode="bm25", use_join_graph=False, use_value_linking=False, use_few_shot=False,
                 use_repair=False, use_result_check=False),
    "hybrid": dict(retrieval_mode="hybrid", use_join_graph=False, use_value_linking=False, use_few_shot=False,
                   use_repair=False, use_result_check=False),
    "hybrid_graph": dict(retrieval_mode="hybrid", use_join_graph=True, use_value_linking=False,
                         use_few_shot=False, use_repair=False, use_result_check=False),
    "hybrid_graph_values": dict(retrieval_mode="hybrid", use_join_graph=True, use_value_linking=True,
                                use_few_shot=False, use_repair=False, use_result_check=False),
    "full": dict(retrieval_mode="hybrid", use_join_graph=True, use_value_linking=True, use_few_shot=False,
                 use_repair=True, use_result_check=True),
    "full_fewshot": dict(retrieval_mode="hybrid", use_join_graph=True, use_value_linking=True,
                         use_few_shot=True, use_repair=True, use_result_check=True),
    "full_self_consistency": dict(retrieval_mode="hybrid", use_join_graph=True, use_value_linking=True,
                                  use_few_shot=True, use_repair=True, use_result_check=True, n_candidates=3),
}
ABLATION_ORDER = ["baseline_full_schema", "bm25", "hybrid", "hybrid_graph", "hybrid_graph_values", "full",
                  "full_fewshot"]
EVAL_DEFAULTS = dict(summarize=False, enforce_limit=False, max_rows=100_000, statement_timeout_ms=30_000,
                     max_seconds=120.0, max_explain_cost=None)


# ---------------------------------------------------------------------------- data
@dataclass
class Item:
    qid: str
    db_id: str
    question: str
    gold_sql: str
    evidence: str = ""
    difficulty: str = ""
    today: date | None = None


@dataclass
class Benchmark:
    name: str
    split: str
    items: list[Item]
    configs: dict[str, TargetConfig]
    fewshot: list[dict] = field(default_factory=list)


def load_demo() -> Benchmark:
    items = [Item(str(q["id"]), "ecommerce", q["question"], q["sql"], difficulty=q["difficulty"],
                  today=date(2026, 12, 10)) for q in json.loads((DATA / "demo_dev.json").read_text())]
    import yaml

    raw = yaml.safe_load((ROOT / "databases.yaml").read_text())
    item = next(d for d in raw["databases"] if d["id"] == "ecommerce")
    cfg = TargetConfig(**item)
    return Benchmark("demo", "dev", items, {"ecommerce": cfg}, json.loads((DATA / "demo_fewshot.json").read_text()))


def load_spider(root: Path) -> Benchmark:
    dev = json.loads((root / "dev.json").read_text())
    train_path = root / "train_spider.json"
    db_dir = root / "database"
    items = [Item(f"spider-{i}", q["db_id"], q["question"], q["query"]) for i, q in enumerate(dev)]
    configs = {d: TargetConfig(id=d, name=d, dialect="sqlite", path=str(db_dir / d / f"{d}.sqlite"))
               for d in sorted({i.db_id for i in items})}
    fewshot = []
    if train_path.exists():  # few-shot only from the train split: no leakage from dev
        fewshot = [{"db_id": q["db_id"], "question": q["question"], "sql": q["query"]}
                   for q in json.loads(train_path.read_text())]
    return Benchmark("spider", "dev", items, configs, fewshot)


def _bird_descriptions(db_path: Path) -> dict[str, str]:
    """BIRD ships per-table CSVs with column descriptions and value notes."""
    out: dict[str, str] = {}
    desc_dir = db_path.parent / "database_description"
    if not desc_dir.exists():
        return out
    for f in desc_dir.glob("*.csv"):
        table = f.stem
        raw = f.read_bytes()
        text = None
        for enc in ("utf-8-sig", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        for row in csv.DictReader(text.splitlines()):
            col = (row.get("original_column_name") or "").strip()
            if not col:
                continue
            parts = [row.get("column_description") or "", row.get("value_description") or ""]
            full = (row.get("column_name") or "").strip()
            if full and full.lower() != col.lower():
                parts.insert(0, full)
            d = " | ".join(p.strip().replace("\n", " ") for p in parts if p and p.strip())
            if d:
                out[f"{table}.{col}"] = d[:300]
    return out


def load_bird(root: Path) -> Benchmark:
    dev = json.loads((root / "dev.json").read_text())
    db_dir = root / "dev_databases"
    items = [Item(f"bird-{q.get('question_id', i)}", q["db_id"], q["question"], q["SQL"],
                  evidence=q.get("evidence", ""), difficulty=q.get("difficulty", ""))
             for i, q in enumerate(dev)]
    configs = {}
    for d in sorted({i.db_id for i in items}):
        path = db_dir / d / f"{d}.sqlite"
        configs[d] = TargetConfig(id=d, name=d, dialect="sqlite", path=str(path), descriptions=_bird_descriptions(path),
                                  evidence_supported=True)
    return Benchmark("bird", "dev", items, configs)


def load(name: str, data_dir: Path | None) -> Benchmark:
    if name == "demo":
        return load_demo()
    if name == "spider":
        return load_spider(data_dir or ROOT / "data" / "spider")
    if name == "bird":
        return load_bird(data_dir or ROOT / "data" / "bird")
    raise SystemExit(f"unknown benchmark {name}")


# ---------------------------------------------------------------------------- helpers
def gold_tables(sql: str) -> set[str]:
    try:
        tree = sqlglot.parse_one(sql, read="sqlite")
    except Exception:  # noqa: BLE001
        return set()
    ctes = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    return {t.name.lower() for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in ctes}


def run_sql(path: Path, sql: str, timeout_s: float = 30.0) -> list[tuple] | None:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    deadline = time.perf_counter() + timeout_s
    conn.set_progress_handler(lambda: 1 if time.perf_counter() > deadline else 0, 10_000)
    try:
        return conn.execute(sql).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def same_result(pred: list[tuple] | None, gold: list[tuple] | None) -> bool:
    """BIRD's official comparison: set of predicted rows == set of gold rows."""
    if pred is None or gold is None:
        return False
    return set(pred) == set(gold)


def pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    return round(v[min(len(v) - 1, round(p / 100 * (len(v) - 1)))], 1)


def make_registry(bench: Benchmark) -> Registry:
    missing = [c.id for c in bench.configs.values() if c.dialect == "sqlite" and not c.sqlite_path.exists()]
    if missing:
        raise SystemExit(f"missing database files for {missing[:5]} - run the download script first")
    reg = Registry(bench.configs)
    for db_id in bench.configs:
        reg.reindex(db_id)  # no-op when the schema is unchanged
    return reg


# ------------------------------------------------------------------- retrieval mode
RETRIEVAL_CONFIGS = {
    "bm25": dict(mode="bm25", values=False, graph=False),
    "dense": dict(mode="dense", values=False, graph=False),
    "hybrid": dict(mode="hybrid", values=False, graph=False),
    "hybrid+values": dict(mode="hybrid", values=True, graph=False),
    "hybrid+values+graph": dict(mode="hybrid", values=True, graph=True),
}


def eval_retrieval(bench: Benchmark, reg: Registry, ks=(3, 5), min_k=3, max_k=8, threshold=0.5) -> dict:
    out = {}
    embedder = None
    for name, cfg in RETRIEVAL_CONFIGS.items():
        recall_at = {k: [] for k in ks}
        sel_recall, sel_size, all_found = [], [], []
        for it in bench.items:
            gold = gold_tables(it.gold_sql)
            if not gold:
                continue
            idx = reg.get(it.db_id)
            embedder = idx.retriever.embedder.name if idx.retriever.embedder else None
            boost = idx.linker.tables_for(it.question + " " + it.evidence) if cfg["values"] else None
            q = f"{it.question} {it.evidence}".strip()
            ranked = idx.retriever.rank(q, cfg["mode"], boost)
            names = [r.table.lower() for r in ranked]
            for k in ks:
                recall_at[k].append(len(gold & set(names[:k])) / len(gold))
            selected = idx.retriever.retrieve(q, cfg["mode"], min_k, max_k, threshold, boost)
            tables = [s.table for s in selected]
            if cfg["graph"]:
                plan = idx.graph.connect(tables)
                tables = plan.tables + plan.disconnected
            chosen = {t.lower() for t in tables}
            sel_recall.append(len(gold & chosen) / len(gold))
            all_found.append(1.0 if gold <= chosen else 0.0)
            sel_size.append(len(chosen))
        n = len(sel_recall)
        out[name] = {
            **{f"recall@{k}": round(statistics.mean(v), 4) for k, v in recall_at.items()},
            "selected_recall": round(statistics.mean(sel_recall), 4),
            "all_gold_tables_selected": round(statistics.mean(all_found), 4),
            "avg_tables_selected": round(statistics.mean(sel_size), 2),
            "n": n,
        }
    avg_tables = statistics.mean(len(reg.get(d).schema.tables) for d in bench.configs)
    return {"configs": out, "embedder": embedder, "avg_tables_per_db": round(avg_tables, 1),
            "cutoff": {"min_k": min_k, "max_k": max_k, "rel_threshold": threshold}}


# --------------------------------------------------------------------------- ex mode
@dataclass
class QResult:
    qid: str
    db_id: str
    difficulty: str
    question: str
    gold_sql: str
    pred_sql: str | None
    correct: bool
    status: str
    repairs: int
    attempts: int
    latency_ms: float
    tokens: int
    cost_usd: float
    table_recall: float | None
    failure: str | None = None


def eval_ex(bench: Benchmark, reg: Registry, preset: str, provider: str | None, model: str | None,
            workers: int, use_cache: bool) -> tuple[dict, list[QResult]]:
    from app.config import get_settings
    from app.llm.gateway import make_gateway

    settings = get_settings()
    llm = make_gateway(settings, provider=provider, model=model)
    cfg = AgentConfig.from_settings(settings, **{**EVAL_DEFAULTS, **PRESETS[preset], "use_cache": use_cache})
    ex_index = ExampleIndex(bench.fewshot) if bench.fewshot else None
    agent = Agent(reg, llm, cfg, examples=(ex_index.similar if ex_index else None))
    gold_cache: dict[str, list[tuple] | None] = {}
    lock = threading.Lock()
    done = [0]

    def one(it: Item) -> QResult:
        path = bench.configs[it.db_id].sqlite_path
        if it.qid not in gold_cache:
            gold_cache[it.qid] = run_sql(path, it.gold_sql)
        st = agent.run(it.question, it.db_id, today=it.today, evidence=it.evidence)
        pred = run_sql(path, st.final_sql) if st.final_sql else None
        gold = gold_tables(it.gold_sql)
        chosen = {t.lower() for t in st.selected_tables}
        r = QResult(it.qid, it.db_id, it.difficulty, it.question, it.gold_sql, st.final_sql,
                    same_result(pred, gold_cache[it.qid]), st.status, st.repairs, len(st.sql_attempts),
                    round(st.elapsed_s * 1000, 1), st.tokens, st.cost_usd,
                    len(gold & chosen) / len(gold) if gold else None, st.failure)
        with lock:
            done[0] += 1
            mark = "✓" if r.correct else "✗"
            print(f"  [{done[0]}/{len(bench.items)}] {mark} {it.qid} {it.question[:70]}", flush=True)
        return r

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, bench.items))
    n = len(results)
    lat = [r.latency_ms for r in results]
    by_diff: dict[str, list[bool]] = {}
    for r in results:
        by_diff.setdefault(r.difficulty or "all", []).append(r.correct)
    recalls = [r.table_recall for r in results if r.table_recall is not None]
    metrics = {
        "ex": round(sum(r.correct for r in results) / n, 4),
        "ex_by_difficulty": {k: round(sum(v) / len(v), 4) for k, v in sorted(by_diff.items())},
        "table_recall": round(statistics.mean(recalls), 4) if recalls else None,
        "repair_rate": round(sum(1 for r in results if r.repairs > 0) / n, 4),
        "fixed_by_repair": round(sum(1 for r in results if r.repairs > 0 and r.correct) / n, 4),
        "give_up_rate": round(sum(1 for r in results if r.status != "ok") / n, 4),
        "latency_ms": {"p50": pct(lat, 50), "p95": pct(lat, 95)},
        "cost_per_question_usd": round(sum(r.cost_usd for r in results) / n, 6),
        "tokens_per_question": round(sum(r.tokens for r in results) / n),
        "statuses": dict(Counter(r.status for r in results)),
        "n": n,
    }
    return metrics, results


# --------------------------------------------------------------------------- output
def write_report(kind: str, bench: Benchmark, payload: dict, results: list[QResult] | None = None) -> Path:
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base = RESULTS / f"{bench.name}-{kind}-{stamp}"
    body = {"benchmark": bench.name, "split": bench.split, "kind": kind, "created": stamp, **payload}
    if results is not None:
        body["questions"] = [asdict(r) for r in results]
    base.with_suffix(".json").write_text(json.dumps(body, indent=2, default=str))
    base.with_suffix(".md").write_text(render_markdown(kind, bench, payload))
    return base


def render_markdown(kind: str, bench: Benchmark, p: dict) -> str:
    lines = [f"# {bench.name} ({bench.split}) — {kind}", ""]
    if kind == "retrieval":
        lines += [f"Embedder: `{p['embedder']}` · avg tables per DB: {p['avg_tables_per_db']} · cutoff: {p['cutoff']}", "",
                  "| Retriever | recall@3 | recall@5 | selected-set recall | all gold tables selected | avg tables selected |",
                  "|---|---|---|---|---|---|"]
        for name, m in p["configs"].items():
            lines.append(f"| {name} | {m['recall@3']:.3f} | {m['recall@5']:.3f} | {m['selected_recall']:.3f} | "
                         f"{m['all_gold_tables_selected']:.3f} | {m['avg_tables_selected']} |")
    else:
        lines += [f"Model: `{p['model']}` ({p['provider']})", "",
                  "| Configuration | EX | Table recall | Repair rate | Give-up rate | p50 latency (ms) | p95 latency (ms) | Cost/q (USD) |",
                  "|---|---|---|---|---|---|---|---|"]
        for name, m in p["presets"].items():
            tr = f"{m['table_recall']:.3f}" if m["table_recall"] is not None else "—"
            lines.append(f"| {name} | {m['ex']:.3f} | {tr} | {m['repair_rate']:.3f} | {m['give_up_rate']:.3f} | "
                         f"{m['latency_ms']['p50']} | {m['latency_ms']['p95']} | {m['cost_per_question_usd']:.5f} |")
    return "\n".join(lines) + "\n"


def save_to_app_db(bench: Benchmark, config: dict, metrics: dict) -> None:
    from app.db.models import EvalRun
    from app.db.session import init_db, session_factory

    init_db()
    with session_factory()() as db:
        db.add(EvalRun(benchmark=bench.name, split=bench.split, config_json=config, metrics_json=metrics))
        db.commit()


# ------------------------------------------------------------------------------ main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["retrieval", "ex"])
    ap.add_argument("--benchmark", default="demo", choices=["demo", "spider", "bird"])
    ap.add_argument("--data-dir", type=Path)
    ap.add_argument("--limit", type=int, help="first N questions (fixed subset, e.g. for CI)")
    ap.add_argument("--preset", default="full_fewshot", choices=list(PRESETS))
    ap.add_argument("--ablation", action="store_true", help="run every preset in ABLATION_ORDER")
    ap.add_argument("--provider")
    ap.add_argument("--model")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--save-db", action="store_true", help="also store metrics in the app DB (eval_runs)")
    ap.add_argument("--min-ex", type=float, help="exit 1 if EX falls below this (CI regression gate)")
    ap.add_argument("--min-recall", type=float, help="exit 1 if hybrid+values+graph selected recall < this")
    args = ap.parse_args()

    bench = load(args.benchmark, args.data_dir)
    if args.limit:
        bench.items = bench.items[: args.limit]
        used = {i.db_id for i in bench.items}
        bench.configs = {k: v for k, v in bench.configs.items() if k in used}
    print(f"{bench.name}: {len(bench.items)} questions over {len(bench.configs)} databases")
    reg = make_registry(bench)

    if args.mode == "retrieval":
        payload = eval_retrieval(bench, reg)
        base = write_report("retrieval", bench, payload)
        print(render_markdown("retrieval", bench, payload))
        print(f"wrote {base.relative_to(ROOT)}.{{json,md}}")
        if args.save_db:
            save_to_app_db(bench, {"mode": "retrieval"}, payload)
        if args.min_recall is not None:
            got = payload["configs"]["hybrid+values+graph"]["selected_recall"]
            if got < args.min_recall:
                print(f"FAIL: selected recall {got:.3f} < {args.min_recall}")
                return 1
        return 0

    from app.config import get_settings

    s = get_settings()
    provider, model = args.provider or s.llm_provider, args.model or s.llm_model
    presets = ABLATION_ORDER if args.ablation else [args.preset]
    all_metrics, all_results = {}, []
    for preset in presets:
        print(f"\n== {preset} ==")
        m, results = eval_ex(bench, reg, preset, provider, model, args.workers, not args.no_cache)
        all_metrics[preset] = m
        all_results += results
        print(f"EX {m['ex']:.3f}  repair {m['repair_rate']:.3f}  give-up {m['give_up_rate']:.3f}  "
              f"p50 {m['latency_ms']['p50']} ms  cost/q ${m['cost_per_question_usd']:.5f}")
        if args.save_db:
            save_to_app_db(bench, {"preset": preset, **PRESETS[preset], "provider": provider, "model": model},
                           m)
    payload = {"provider": provider, "model": model, "presets": all_metrics}
    base = write_report("ex", bench, payload, all_results)
    print("\n" + render_markdown("ex", bench, payload))
    print(f"wrote {base.relative_to(ROOT)}.{{json,md}}")
    if args.min_ex is not None and min(m["ex"] for m in all_metrics.values()) < args.min_ex:
        print(f"FAIL: EX below {args.min_ex}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
