from datetime import date

from app.schema.graph import SchemaGraph
from app.schema.introspect import infer_foreign_keys
from app.schema.models import Column, ForeignKey, Schema, Table
from app.schema.values import resolve_dates


def test_introspection(idx):
    s = idx.schema
    assert "orders" in s.table_names
    assert s.table("customers").column("email") is None  # blocked column removed
    assert s.table("orders").column("status").description.startswith("one of")
    assert s.table("orders").row_count == 12000
    assert len(s.table("products").sample_rows) == 3
    assert any(f.condition == "returns.order_item_id = order_items.id" for f in s.foreign_keys)


def test_join_path_adds_bridge_tables(idx):
    plan = idx.graph.connect(["customers", "products"])
    # customers -> reviews -> products is shortest; either bridge is a valid connection
    assert plan.bridges and not plan.disconnected
    plan = idx.graph.connect(["returns", "customers"])
    assert set(plan.bridges) == {"order_items", "orders"}
    assert "orders.customer_id = customers.id" in plan.conditions


def test_disconnected_table_reported():
    s = Schema("x", "sqlite", [Table("a", [Column("id", "INT", primary_key=True)]),
                               Table("b", [Column("id", "INT", primary_key=True)])])
    plan = SchemaGraph(s).connect(["a", "b"])
    assert plan.disconnected == ["b"]


def test_infer_foreign_keys():
    s = Schema("x", "sqlite", [
        Table("customers", [Column("id", "INT", primary_key=True)]),
        Table("category", [Column("category_code", "TEXT", primary_key=True)]),
        Table("orders", [Column("id", "INT", primary_key=True), Column("customer_id", "INT"),
                         Column("category_code", "TEXT")]),
    ])
    fks = infer_foreign_keys(s)
    conds = {f.condition for f in fks}
    assert "orders.customer_id = customers.id" in conds
    assert "orders.category_code = category.category_code" in conds
    assert all(f.inferred for f in fks)


def test_declared_edges_preferred_over_inferred():
    s = Schema("x", "sqlite", [Table("a", [Column("id", "INT", primary_key=True)]),
                               Table("b", [Column("a_id", "INT")])],
               [ForeignKey("b", "a_id", "a", "id")])
    assert infer_foreign_keys(s) == []


def test_value_linker(idx):
    hints = [m.hint for m in idx.linker.link("How many orders were returned via the mobile channel?")]
    assert "orders.status = 'RETURNED'" in hints
    assert "orders.channel = 'mobile'" in hints
    hints = [m.hint for m in idx.linker.link("customers in india")]
    assert "customers.country = 'India'" in hints


def test_value_linker_respects_allowed_tables(idx):
    ms = idx.linker.link("suppliers from Germany", allowed_tables={"suppliers"})
    assert ms and all(m.table == "suppliers" for m in ms)


def test_resolve_dates():
    today = date(2026, 12, 10)
    r = {d.phrase: (d.start.isoformat(), d.end.isoformat()) for d in resolve_dates(
        "orders last month vs this year, last 30 days, in 2025 and march 2026", today)}
    assert r["last month"] == ("2026-11-01", "2026-12-01")
    assert r["this year"] == ("2026-01-01", "2027-01-01")
    assert r["last 30 days"] == ("2026-11-10", "2026-12-11")
    assert r["in 2025"] == ("2025-01-01", "2026-01-01")
    assert r["march 2026"] == ("2026-03-01", "2026-04-01")
    jan = {d.phrase: d for d in resolve_dates("last month", date(2026, 1, 15))}
    assert jan["last month"].start == date(2025, 12, 1)


def test_description_change_changes_index_version():
    from app.schema.models import Column, Schema, Table

    def schema(desc):
        return Schema("d", "postgres", [Table("College", [Column("fees", "INTEGER", description=desc)])])

    assert schema("").structure_hash() != schema("yearly fees in rupees").structure_hash()
    assert schema("x").structure_hash() == schema("x").structure_hash()
