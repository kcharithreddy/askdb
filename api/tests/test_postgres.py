"""Integration tests against a real PostgreSQL demo database.

Run with ASKDB_TEST_PG_URL=postgresql://askdb_reader:reader@localhost:5432/demo (the docker-compose
`postgres-demo` service, or any server loaded with ops/postgres/*.sql). Skipped otherwise.
"""

import os
from datetime import date

import pytest

from app.schema.connection import TargetConfig, load_configs
from app.sql.executor import ExecError, Executor

PG_URL = os.environ.get("ASKDB_TEST_PG_URL")
pytestmark = [pytest.mark.postgres, pytest.mark.skipif(not PG_URL, reason="ASKDB_TEST_PG_URL not set")]


@pytest.fixture(scope="module")
def pg_cfg(isolated_env) -> TargetConfig:
    os.environ["ASKDB_DEMO_DB_URL"] = PG_URL
    return load_configs()["ecommerce_pg"]


@pytest.fixture(scope="module")
def pg_index(pg_cfg, registry):
    registry.reindex("ecommerce_pg", force=True)
    return registry.get("ecommerce_pg")


def test_introspection_respects_grants_and_comments(pg_index):
    s = pg_index.schema
    assert len(s.tables) == 12
    customers = s.table("customers")
    assert customers.column("email") is None  # no column privilege AND blocked in config
    assert s.table("orders").description == "Customer orders (one row per checkout)"
    assert any(f.condition == "orders.customer_id = customers.id" and not f.inferred for f in s.foreign_keys)
    assert s.table("orders").column("order_date").type.startswith("TIMESTAMP")


def test_reader_cannot_write_even_without_guard(pg_cfg):
    ex = Executor(pg_cfg, timeout_ms=2000)
    for sql in ["DELETE FROM orders", "UPDATE products SET price = 0", "CREATE TABLE x (id int)"]:
        with pytest.raises(ExecError) as e:
            ex.run(sql)
        assert e.value.type == "permission", sql
    assert ex.run("SELECT COUNT(*) FROM orders").rows == [[12000]]


def test_statement_timeout(pg_cfg):
    ex = Executor(pg_cfg, timeout_ms=500)
    with pytest.raises(ExecError) as e:
        ex.run("SELECT pg_sleep(3)")
    assert e.value.type == "timeout"
    assert ex.run("SELECT 1").rows == [[1]]  # pooled connection still usable


def test_explain_cost_limit(pg_cfg):
    ex = Executor(pg_cfg, timeout_ms=5000, max_explain_cost=1000)
    with pytest.raises(ExecError) as e:
        ex.run("SELECT * FROM order_items a CROSS JOIN order_items b")
    assert e.value.type == "too_expensive"


def test_unknown_column_message(pg_cfg):
    ex = Executor(pg_cfg)
    with pytest.raises(ExecError) as e:
        ex.run("SELECT r.date FROM returns r")
    assert e.value.type == "unknown_name" and "r.date" in e.value.message


def test_agent_end_to_end_on_postgres(pg_index, registry):
    from app.agent.machine import Agent, AgentConfig
    from tests.conftest import is_summary, make_llm

    sql = ("SELECT p.name, COUNT(*) AS returns FROM returns r JOIN order_items oi ON r.order_item_id = oi.id "
           "JOIN products p ON oi.product_id = p.id WHERE r.created_at >= '2026-11-01' "
           "AND r.created_at < '2026-12-01' GROUP BY p.name ORDER BY returns DESC LIMIT 5")
    llm, _ = make_llm(lambda s, u, n: {"summary": "ok", "explanation": "ok"} if is_summary(s)
                      else {"reasoning": "", "sql": sql})
    st = Agent(registry, llm, AgentConfig()).run("Which 5 products had the most returns last month?",
                                                 "ecommerce_pg", today=date(2026, 12, 10))
    assert st.status == "ok", st.failure
    assert st.result["rows"][0][0].startswith("Wireless Earbuds")
    assert st.chart["type"] == "bar"
