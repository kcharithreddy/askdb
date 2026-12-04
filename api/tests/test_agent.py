from app.agent.machine import Agent, AgentConfig
from tests.conftest import TODAY, is_rewrite, is_summary, make_llm

GOOD = ("SELECT p.name, COUNT(*) AS returns FROM returns r JOIN order_items oi ON r.order_item_id = oi.id "
        "JOIN products p ON oi.product_id = p.id WHERE r.created_at >= '2026-11-01' AND r.created_at < '2026-12-01' "
        "GROUP BY p.name ORDER BY returns DESC LIMIT 5")
Q = "Which 5 products had the most returns last month?"


def summary_reply():
    return {"summary": "Wireless earbuds had the most returns.", "explanation": "Counts returns per product."}


def agent_with(fn, **cfg):
    llm, script = make_llm(fn)
    from app.schema.registry import get_registry

    return Agent(get_registry(), llm, AgentConfig(**cfg)), script


def test_happy_path(registry):
    def fn(system, user, n):
        return summary_reply() if is_summary(system) else {"reasoning": "count returns", "sql": GOOD}

    agent, script = agent_with(fn)
    st = agent.run(Q, "ecommerce", today=TODAY)
    assert st.status == "ok", st.failure
    assert st.result["row_count"] == 5
    assert st.result["rows"][0][0].startswith("Wireless Earbuds")
    assert st.chart["type"] == "bar"
    assert st.summary and st.repairs == 0
    # the prompt carried the pruned schema, join hints and the resolved date range
    _, prompt = script.calls[0]
    assert "CREATE TABLE returns" in prompt and "CREATE TABLE marketing_campaigns" not in prompt
    assert "returns.order_item_id = order_items.id" in prompt
    assert "'2026-11-01'" in prompt and "Today is 2026-12-10" in prompt
    steps = [e["data"].get("step") for e in st.events if e["event"] == "step"]
    assert steps == ["rewrite", "retrieve", "link", "generate", "validate", "execute", "check"]
    assert st.events[-1]["event"] == "result"


def test_repairs_unknown_column_from_guard(registry):
    def fn(system, user, n):
        if is_summary(system):
            return summary_reply()
        if "Previous attempts" in user:
            assert "Column r.date does not exist" in user and "created_at" in user
            return {"reasoning": "fixed", "sql": GOOD}
        return {"reasoning": "", "sql": GOOD.replace("r.created_at", "r.date")}

    agent, _ = agent_with(fn)
    st = agent.run(Q, "ecommerce", today=TODAY)
    assert st.status == "ok" and st.repairs == 1
    assert st.sql_attempts[0].error["stage"] == "guard"


def test_repairs_execution_error(registry):
    def fn(system, user, n):
        if is_summary(system):
            return summary_reply()
        if "Previous attempts" in user:
            return {"reasoning": "fixed", "sql": "SELECT COUNT(*) AS n FROM orders"}
        return {"reasoning": "", "sql": "SELECT COUNT(*) AS n FROM orders WHERE no_such_fn(id) = 1"}

    agent, _ = agent_with(fn)
    st = agent.run("How many orders are there?", "ecommerce", today=TODAY)
    assert st.status == "ok" and st.repairs == 1
    assert st.sql_attempts[0].error["stage"] == "execute"
    assert st.result["rows"] == [[12000]] and st.chart["type"] == "stat"


def test_gives_up_after_max_repairs(registry):
    agent, script = agent_with(lambda s, u, n: {"reasoning": "", "sql": "SELECT nope FROM orders"}, max_repairs=3)
    st = agent.run("How many orders?", "ecommerce", today=TODAY)
    assert st.status == "gave_up" and st.repairs == 3
    assert len(script.calls) == 4  # 1 generate + 3 repairs
    assert st.events[-1]["event"] == "gave_up"


def test_no_repair_when_disabled(registry):
    agent, script = agent_with(lambda s, u, n: {"reasoning": "", "sql": "SELECT nope FROM orders"}, use_repair=False)
    st = agent.run("How many orders?", "ecommerce", today=TODAY)
    assert st.status == "gave_up" and len(script.calls) == 1


def test_destructive_sql_never_runs(registry):
    agent, _ = agent_with(lambda s, u, n: {"reasoning": "", "sql": "DROP TABLE orders"}, max_repairs=1)
    st = agent.run("delete everything", "ecommerce", today=TODAY)
    assert st.status == "gave_up"
    assert all(a.error["stage"] == "guard" for a in st.sql_attempts)
    assert registry.get("ecommerce").schema.table("orders") is not None


def test_check_triggers_one_repair_for_empty_result(registry):
    def fn(system, user, n):
        if is_summary(system):
            return summary_reply()
        if "Previous attempts" in user:
            assert "returned no rows" in user
            return {"reasoning": "", "sql": "SELECT COUNT(*) AS n FROM orders WHERE status = 'RETURNED'"}
        return {"reasoning": "", "sql": "SELECT COUNT(*) AS n FROM orders WHERE status = 'returned' GROUP BY status"}

    agent, _ = agent_with(fn)
    st = agent.run("How many orders were returned?", "ecommerce", today=TODAY)
    assert st.status == "ok" and st.check_repairs == 1
    assert st.result["rows"] == [[827]]


def test_value_hint_in_prompt(registry):
    seen = {}

    def fn(system, user, n):
        seen.setdefault("prompt", user)
        return summary_reply() if is_summary(system) else {"reasoning": "", "sql": "SELECT 1 AS x"}

    agent, _ = agent_with(fn)
    agent.run("How many orders were returned?", "ecommerce", today=TODAY)
    assert "orders.status = 'RETURNED'" in seen["prompt"]


def test_follow_up_is_rewritten(registry):
    def fn(system, user, n):
        if is_rewrite(system):
            assert "and only for 2025?" in user
            return {"standalone_question": "How many orders were placed in 2025?"}
        if is_summary(system):
            return summary_reply()
        assert "in 2025" in user
        return {"reasoning": "", "sql": "SELECT COUNT(*) AS n FROM orders WHERE order_date LIKE '2025%'"}

    agent, _ = agent_with(fn)
    history = [{"role": "user", "content": "How many orders were placed?"},
               {"role": "assistant", "content": "12000 orders."}]
    st = agent.run("and only for 2025?", "ecommerce", history=history, today=TODAY)
    assert st.status == "ok" and st.standalone_question == "How many orders were placed in 2025?"


def test_unanswerable_question(registry):
    agent, _ = agent_with(lambda s, u, n: {"reasoning": "There is no weather data.", "sql": ""})
    st = agent.run("What was the weather in Paris?", "ecommerce", today=TODAY)
    assert st.status == "gave_up" and "weather" in st.failure


def test_self_consistency_majority_vote(registry):
    replies = {0: "SELECT COUNT(*) AS n FROM orders",
               1: "SELECT COUNT(*) AS n FROM orders WHERE status = 'DELIVERED'",
               2: "SELECT COUNT(id) AS n FROM orders"}

    def fn(system, user, n):
        if is_summary(system):
            return summary_reply()
        i = int(user.split("Independent attempt #")[1].split(":")[0]) - 1
        return {"reasoning": "", "sql": replies[i]}

    agent, _ = agent_with(fn, n_candidates=3)
    st = agent.run("How many orders are there?", "ecommerce", today=TODAY)
    assert st.status == "ok" and st.result["rows"] == [[12000]]
    gen_event = next(e for e in st.events if e["data"].get("step") == "generate")
    assert gen_event["data"]["votes"] == 2


def test_token_budget(registry):
    agent, _ = agent_with(lambda s, u, n: {"reasoning": "", "sql": "SELECT nope FROM orders"}, max_tokens=10)
    st = agent.run("How many orders?", "ecommerce", today=TODAY)
    assert st.status == "gave_up" and "token budget" in st.failure


def test_llm_error_is_reported(registry):
    from app.llm.gateway import LLMError

    def fn(system, user, n):
        raise LLMError("auth", "bad key")

    agent, _ = agent_with(fn)
    st = agent.run("How many orders?", "ecommerce", today=TODAY)
    assert st.status == "error" and "auth" in st.failure


def test_full_schema_baseline(registry):
    seen = {}

    def fn(system, user, n):
        seen.setdefault("p", user)
        return summary_reply() if is_summary(system) else {"reasoning": "", "sql": "SELECT 1 AS x"}

    agent, _ = agent_with(fn, retrieval_mode="none", use_value_linking=False, use_join_graph=False)
    agent.run("How many orders?", "ecommerce", today=TODAY)
    assert seen["p"].count("CREATE TABLE") == 12
