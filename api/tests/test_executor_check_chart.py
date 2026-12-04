import pytest

from app.agent.check import check_result, expected_top_n
from app.answer.chart import suggest_chart
from app.sql.executor import ExecError, Executor


@pytest.fixture(scope="module")
def ex(idx):
    return Executor(idx.cfg, timeout_ms=1000, max_rows=100)


def test_executes_and_truncates(ex):
    r = ex.run("SELECT id FROM orders")
    assert r.row_count == 100 and r.truncated and r.columns == ["id"]


def test_writes_are_impossible_even_without_the_guard(ex):
    with pytest.raises(ExecError) as e:
        ex.run("DELETE FROM orders")
    assert e.value.type == "permission"


def test_timeout(ex):
    with pytest.raises(ExecError) as e:
        ex.run("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT MAX(x) FROM c")
    assert e.value.type == "timeout"


def test_unknown_column_is_classified(ex):
    with pytest.raises(ExecError) as e:
        ex.run("SELECT nope FROM orders")
    assert e.value.type == "unknown_name"


def test_expected_top_n():
    assert expected_top_n("Which 5 products had the most returns?") == 5
    assert expected_top_n("top ten customers") == 10
    assert expected_top_n("how many orders") is None


def test_checker_flags():
    assert check_result("list orders", "SELECT id FROM orders", "sqlite", ["id"], [], 0, False)
    notes = check_result("top 5 products", "SELECT name FROM products", "sqlite", ["name"],
                         [[str(i)] for i in range(100)], 100, False)
    assert any("about 5" in n for n in notes)
    assert check_result("top 5 products", "SELECT name FROM products LIMIT 5", "sqlite", ["name"],
                        [[str(i)] for i in range(5)], 5, False) == []
    dup = check_result("customer countries", "SELECT c.country FROM customers c JOIN orders o ON o.customer_id = c.id",
                       "sqlite", ["country"], [["India"]] * 10, 10, False)
    assert any("duplicates" in n for n in dup)
    nulls = check_result("x", "SELECT a FROM t", "sqlite", ["a"], [[None], [None]], 2, False)
    assert any("NULL" in n for n in nulls)


def test_chart_rules():
    assert suggest_chart(["n"], [[42]])["type"] == "stat"
    line = suggest_chart(["month", "orders"], [["2026-01", 10], ["2026-02", 12]])
    assert line == {"type": "line", "x": "month", "y": ["orders"], "series": None}
    bar = suggest_chart(["name", "returns"], [["a", 3], ["b", 2]])
    assert bar == {"type": "bar", "x": "name", "y": ["returns"]}
    assert suggest_chart(["name", "city"], [["a", "x"], ["b", "y"]]) is None
    assert suggest_chart(["year", "revenue"], [[2025, 1.0], [2026, 2.0]])["type"] == "line"
