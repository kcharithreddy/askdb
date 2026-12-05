"""The eval harness itself: an oracle LLM that returns the gold SQL must score EX = 1.0,
and a wrong answer must score 0. This checks the harness, not any model."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))


@pytest.fixture(scope="module")
def R(isolated_env):
    import run_eval

    return run_eval


def test_gold_tables(R):
    assert R.gold_tables("WITH t AS (SELECT * FROM orders) SELECT * FROM t JOIN customers c ON 1=1") == {
        "orders", "customers"}


def test_same_result_is_set_based(R):
    assert R.same_result([(1,), (2,)], [(2,), (1,)])
    assert not R.same_result([(1,)], [(1,), (2,)])
    assert not R.same_result(None, [(1,)])


def test_oracle_scores_100_percent(R, registry, monkeypatch, isolated_env):
    bench = R.load_demo()
    bench.configs["ecommerce"].path = str(isolated_env / "ecommerce.sqlite")
    bench.items = bench.items[:12]
    gold = {it.question: it.gold_sql for it in bench.items}

    from app.llm import gateway

    def oracle(system, user):
        q = user.split("### Question\n")[1].split("\n")[0].strip()
        return {"reasoning": "oracle", "sql": gold[q]}

    monkeypatch.setattr(gateway, "make_gateway",
                        lambda *a, **k: gateway.LLMGateway(gateway.FakeProvider(responder=oracle), "oracle"))
    m, results = R.eval_ex(bench, registry, "full_fewshot", "fake", "oracle", workers=2, use_cache=False)
    assert m["ex"] == 1.0, [r for r in results if not r.correct]
    assert m["give_up_rate"] == 0.0 and m["n"] == 12

    monkeypatch.setattr(gateway, "make_gateway", lambda *a, **k: gateway.LLMGateway(
        gateway.FakeProvider(responder=lambda s, u: {"reasoning": "", "sql": "SELECT 42"}), "wrong"))
    m2, _ = R.eval_ex(bench, registry, "baseline_full_schema", "fake", "wrong", workers=2, use_cache=False)
    assert m2["ex"] == 0.0
