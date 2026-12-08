import pytest

from app.sql.guard import SQLGuard, transpile


@pytest.fixture(scope="module")
def guard(idx):
    return SQLGuard(idx.schema, "sqlite", max_rows=1000)


@pytest.mark.parametrize("sql", [
    "INSERT INTO orders (id) VALUES (1)",
    "UPDATE orders SET status = 'X'",
    "DELETE FROM orders",
    "DROP TABLE orders",
    "ALTER TABLE orders ADD COLUMN x INT",
    "CREATE TABLE x (id INT)",
    "SELECT 1; DROP TABLE orders",
    "SELECT * INTO backup FROM orders",
    "PRAGMA writable_schema = 1",
    "ATTACH DATABASE '/tmp/x.db' AS x",
    "SELECT load_extension('evil')",
    "WITH d AS (DELETE FROM orders RETURNING id) SELECT * FROM d",
])
def test_rejects_anything_but_one_select(guard, sql):
    assert not guard.check(sql).ok


def test_rejects_postgres_side_effect_functions(idx):
    g = SQLGuard(idx.schema, "postgres")
    for sql in ["SELECT pg_sleep(10)", "SELECT pg_read_file('/etc/passwd')", "SELECT * FROM dblink('x', 'y')",
                "SELECT set_config('a', 'b', false)", "SELECT id FROM orders FOR UPDATE"]:
        r = g.check(sql)
        assert not r.ok, sql


def test_accepts_and_adds_limit(guard):
    r = guard.check("SELECT status, COUNT(*) FROM orders GROUP BY status")
    assert r.ok and r.limit_applied and r.sql.upper().endswith("LIMIT 1000")
    assert r.tables == ["orders"]


def test_caps_large_limit_and_keeps_small(guard):
    assert guard.check("SELECT id FROM orders LIMIT 50000").sql.endswith("LIMIT 1000")
    small = guard.check("SELECT id FROM orders LIMIT 5")
    assert small.ok and not small.limit_applied and small.sql == "SELECT id FROM orders LIMIT 5"


def test_unknown_column_suggests_real_names(guard):
    r = guard.check("SELECT r.date FROM returns r")
    assert not r.ok
    assert r.issues[0].type == "unknown_column"
    assert "created_at" in r.error_message  # the columns of the table are listed for the repair step


def test_unknown_table_suggests(guard):
    r = guard.check("SELECT * FROM orderz")
    assert r.issues[0].type == "unknown_table" and "orders" in r.issues[0].suggestions


def test_blocked_column_is_unknown(guard):
    assert not guard.check("SELECT email FROM customers").ok


@pytest.mark.parametrize("sql", [
    "WITH t AS (SELECT customer_id, COUNT(*) AS c FROM orders GROUP BY customer_id) SELECT t.c FROM t ORDER BY c DESC",
    "SELECT name FROM products WHERE id IN (SELECT product_id FROM order_items oi WHERE oi.order_id = products.id)",
    "SELECT x.n FROM (SELECT COUNT(*) AS n FROM orders) AS x",
    "SELECT strftime('%Y-%m', order_date) AS month, COUNT(*) AS n FROM orders GROUP BY month ORDER BY n DESC",
    "SELECT country FROM customers UNION SELECT country FROM suppliers",
    "SELECT p.name FROM products p WHERE EXISTS (SELECT 1 FROM reviews r WHERE r.product_id = p.id AND r.rating = 5)",
    "SELECT c.country, (SELECT COUNT(*) FROM orders o WHERE o.customer_id = c.id) AS n FROM customers c",
    "SELECT o.* FROM orders o",
])
def test_valid_queries_pass(guard, sql):
    r = guard.check(sql)
    assert r.ok, r.error_message


def test_syntax_error(guard):
    r = guard.check("SELEC id FROM orders")
    assert not r.ok


def test_transpile_postgres_to_sqlite():
    out = transpile("SELECT name FROM t WHERE name ILIKE '%a%'", "postgres", "sqlite")
    assert "LIKE" in out.upper()


# --------------------------------------------------- mixed-case names (e.g. Prisma schemas on Postgres)
from app.schema.models import Column, ForeignKey, Schema, Table  # noqa: E402
from app.sql.identifiers import ident, needs_quotes  # noqa: E402


@pytest.fixture
def prisma_schema():
    cols = lambda *names: [Column(n, "TEXT") for n in names]  # noqa: E731
    return Schema("p", "postgres", [
        Table("College", cols("id", "name", "placementRate", "city")),
        Table("Review", cols("id", "rating", "collegeId", "userId")),
        Table("User", cols("id", "name")),
    ], [ForeignKey("Review", "collegeId", "College", "id")])


def test_identifier_quoting_rules():
    assert not needs_quotes("orders", "postgres") and not needs_quotes("order_items", "sqlite")
    assert needs_quotes("College", "postgres") and not needs_quotes("College", "sqlite")
    assert needs_quotes("user", "postgres") and needs_quotes("order", "sqlite")  # reserved words
    assert ident("placementRate", "postgres") == '"placementRate"' and ident("city", "postgres") == "city"


def test_postgres_mixed_case_names_are_quoted(prisma_schema):
    g = SQLGuard(prisma_schema, "postgres", max_rows=50)
    r = g.check("SELECT name, placementRate FROM College WHERE city = 'Pune'")
    assert r.ok and r.sql == """SELECT name, "placementRate" FROM "College" WHERE city = 'Pune' LIMIT 50"""
    r = g.check('SELECT c.name, AVG(r.rating) FROM review r JOIN College c ON r.collegeid = c.id GROUP BY c.name')
    assert r.ok and '"Review" AS r' in r.sql and 'r."collegeId" = c.id' in r.sql
    assert g.check("SELECT name FROM User").sql.startswith('SELECT name FROM "User"')


def test_postgres_case_fix_leaves_own_names_alone(prisma_schema):
    g = SQLGuard(prisma_schema, "postgres", max_rows=50, enforce_limit=False)
    sql = 'WITH top AS (SELECT "placementRate" AS rate FROM "College") SELECT rate FROM top'
    assert g.check(sql).sql == sql  # already correct: unchanged
    r = g.check('SELECT city, COUNT(*) AS placementrate FROM "College" GROUP BY city ORDER BY placementrate')
    assert r.ok and r.sql.endswith("ORDER BY placementrate")  # an alias, not the real column


def test_sqlite_names_are_not_rewritten(prisma_schema):
    sqlite_schema = Schema("p", "sqlite", prisma_schema.tables, prisma_schema.foreign_keys)
    sql = "SELECT name, placementRate FROM College"
    assert SQLGuard(sqlite_schema, "sqlite", enforce_limit=False).check(sql).sql == sql


def test_join_and_value_hints_quote_for_postgres(prisma_schema):
    from app.schema.values import ValueMatch

    assert prisma_schema.foreign_keys[0].sql("postgres") == '"Review"."collegeId" = "College".id'
    assert prisma_schema.foreign_keys[0].condition == "Review.collegeId = College.id"
    assert ValueMatch("pune", "College", "city", "Pune", 100).sql_hint("postgres") == '"College".city = \'Pune\''
