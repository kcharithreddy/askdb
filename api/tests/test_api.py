import json

import pytest
from fastapi.testclient import TestClient

from tests.conftest import is_rewrite, is_summary, make_llm


def parse_sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def llm_fn(system, user, n):
    if is_summary(system):
        return {"summary": "There are 12000 orders.", "explanation": "Counts all orders."}
    if is_rewrite(system):
        return {"standalone_question": "How many orders were placed in 2025?"}
    if "2025" in user.split("### Question")[-1]:
        return {"reasoning": "", "sql": "SELECT COUNT(*) AS n FROM orders WHERE order_date LIKE '2025%'"}
    return {"reasoning": "", "sql": "SELECT COUNT(*) AS n FROM orders"}


@pytest.fixture(scope="module")
def client(registry):
    from app import services
    from app.main import app

    llm, _ = make_llm(llm_fn)
    services.set_llm(llm)
    with TestClient(app) as c:
        yield c
    services.set_llm(None)


@pytest.fixture(scope="module")
def token(client):
    r = client.post("/auth/login", json={"email": "admin@askdb.local", "password": "admin"})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def H(token):
    return {"Authorization": f"Bearer {token}"}


def test_health_and_metrics(client):
    assert client.get("/healthz").json() == {"ok": True}
    assert "askdb_runs_total" in client.get("/metrics").text


def test_auth_required(client):
    assert client.get("/databases").status_code == 401
    assert client.post("/auth/login", json={"email": "admin@askdb.local", "password": "nope"}).status_code == 401


def test_databases_and_schema(client, token):
    dbs = client.get("/databases", headers=H(token)).json()
    assert {"ecommerce", "ecommerce_pg"} <= {d["id"] for d in dbs}
    s = client.get("/databases/ecommerce/schema", headers=H(token)).json()
    assert any(t["name"] == "orders" for t in s["tables"])
    customers = next(t for t in s["tables"] if t["name"] == "customers")
    assert "email" not in [c["name"] for c in customers["columns"]]
    assert client.get("/databases/nope/schema", headers=H(token)).status_code == 404


def test_reindex_admin(client, token):
    r = client.post("/databases/ecommerce/index", headers=H(token))
    assert r.status_code == 200 and r.json()["rebuilt"] is False


def test_ask_streams_steps_and_saves_run(client, token):
    r = client.post("/ask", headers=H(token), json={"question": "How many orders are there?",
                                                     "database_id": "ecommerce", "today": "2026-12-10"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(r.text)
    names = [e for e, _ in events]
    assert names[0] == "start" and names[-1] == "done" and "result" in names
    steps = [d["step"] for e, d in events if e == "step"]
    assert steps[:4] == ["rewrite", "retrieve", "link", "generate"]
    result = dict(events)["result"]
    assert result["rows"] == [[12000]] and result["chart"]["type"] == "stat"
    done = dict(events)["done"]
    run = client.get(f"/runs/{done['run_id']}", headers=H(token)).json()
    assert run["status"] == "ok" and run["final_sql"].startswith("SELECT COUNT(*)")
    assert [s["step"] for s in run["steps"]][:3] == ["rewrite", "retrieve", "link"]

    # follow-up in the same conversation is rewritten using history
    r2 = client.post("/ask", headers=H(token), json={"question": "and only for 2025?", "database_id": "ecommerce",
                                                      "conversation_id": done["conversation_id"]})
    ev2 = dict(parse_sse(r2.text))
    assert ev2["step"]["step"] in ("check", "execute", "validate", "rewrite", "retrieve", "link", "generate")
    rewrite = next(d for e, d in parse_sse(r2.text) if e == "step" and d["step"] == "rewrite")
    assert rewrite["changed"] and "2025" in rewrite["standalone_question"]

    conv = client.get(f"/conversations/{done['conversation_id']}", headers=H(token)).json()
    assert [m["role"] for m in conv["messages"]] == ["user", "assistant", "user", "assistant"]
    assert conv["messages"][1]["run"]["status"] == "ok"
    assert client.get("/conversations", headers=H(token)).json()

    # feedback + promotion to the few-shot library
    assert client.post(f"/runs/{done['run_id']}/feedback", headers=H(token), json={"rating": 1}).status_code == 201
    assert client.post(f"/runs/{done['run_id']}/feedback", headers=H(token), json={"rating": 5}).status_code == 400
    assert client.post(f"/runs/{done['run_id']}/promote", headers=H(token)).status_code == 201
    from app.services import examples

    assert examples("ecommerce", "how many orders exist", 3)

    m = client.get("/admin/metrics", headers=H(token)).json()
    assert m["runs"] >= 2 and m["feedback"]["up"] >= 1 and m["latency_ms"]["p50"] is not None


def test_ask_unknown_database(client, token):
    r = client.post("/ask", headers=H(token), json={"question": "x", "database_id": "nope"})
    assert r.status_code == 404


def test_non_admin_user(client, token):
    r = client.post("/auth/users", headers=H(token), json={"email": "user@x.io", "password": "pw"})
    assert r.status_code == 201
    t2 = client.post("/auth/login", json={"email": "user@x.io", "password": "pw"}).json()["access_token"]
    assert client.get("/admin/metrics", headers=H(t2)).status_code == 403
    assert client.post("/databases/ecommerce/index", headers=H(t2)).status_code == 403
    # users cannot see other users' runs
    runs = client.get("/conversations", headers=H(t2)).json()
    assert runs == []


def test_rate_limit():
    from app.auth.ratelimit import RateLimiter

    rl = RateLimiter(per_minute=2)
    assert rl.hit("u")[0] and rl.hit("u")[0] and not rl.hit("u")[0]
    assert rl.hit("other")[0]
