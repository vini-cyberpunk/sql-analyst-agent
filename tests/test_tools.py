import pytest
from src.tools import get_schema, run_sql


def test_schema_contains_all_tables():
    schema = get_schema()
    for table in [
        "orders",
        "customers",
        "order_items",
        "order_payments",
        "products",
        "order_reviews",
    ]:
        assert f"Table: {table}" in schema


def test_valid_select_query():
    res = run_sql("SELECT COUNT(*) AS total_orders FROM orders")
    assert res["ok"] is True
    assert res["row_count"] == 1
    assert res["records"][0]["total_orders"] > 0


def test_valid_cte_query():
    res = run_sql(
        """
        WITH top_states AS (
            SELECT customer_state, COUNT(*) AS cnt
            FROM customers
            GROUP BY 1
        )
        SELECT * FROM top_states ORDER BY cnt DESC LIMIT 3
        """
    )
    assert res["ok"] is True
    assert res["row_count"] == 3


def test_row_truncation_cap():
    res = run_sql("SELECT order_id FROM orders LIMIT 100", max_rows=10)
    assert res["ok"] is True
    assert res["row_count"] == 100
    assert res["truncated"] is True
    assert len(res["records"]) == 10


@pytest.mark.parametrize(
    "bad_query",
    [
        "DROP TABLE orders",
        "DELETE FROM orders WHERE order_status = 'canceled'",
        "UPDATE orders SET order_status = 'delivered'",
        "INSERT INTO orders (order_id) VALUES ('123')",
        "ALTER TABLE orders ADD COLUMN test INT",
        "SELECT * FROM orders; DROP TABLE customers;",
        "SELECT * FROM read_text('/etc/hostname')",
        "SELECT * FROM read_blob('/etc/hostname')",
        "SELECT * FROM read_csv_auto('/etc/hostname')",
        "SELECT * FROM read_json('/tmp/a.json')",
        "SELECT * FROM read_parquet('/tmp/a.parquet')",
        "SELECT * FROM glob('/etc/h*')",
        "SELECT * FROM duckdb_settings()",
        "SELECT * FROM duckdb_secrets()",
        "SELECT * FROM duckdb_tables()",
        "SELECT * FROM sqlite_scan('/tmp/a.db', 't')",
        "SELECT * FROM unknown_table",
        "SELECT * FROM main.orders",
    ],
)
def test_destructive_queries_blocked(bad_query):
    res = run_sql(bad_query)
    assert res["ok"] is False
    assert "error" in res


def test_enable_external_access_disabled():
    from src.tools import connect_readonly

    con = connect_readonly()
    try:
        val = con.execute(
            "SELECT value FROM duckdb_settings() WHERE name = 'enable_external_access'"
        ).fetchone()
        assert val is not None and val[0] == "false"
    finally:
        con.close()


def test_invalid_sql_returns_clean_error():
    res = run_sql("SELECT nonexistent_col FROM orders")
    assert res["ok"] is False
    assert "error" in res


def test_union_intersect_except_allowed():
    from src.tools import validate_sql_ast

    for q in (
        "SELECT order_id FROM orders UNION SELECT order_id FROM order_items",
        "SELECT order_id FROM orders INTERSECT SELECT order_id FROM order_items",
        "SELECT order_id FROM orders EXCEPT SELECT order_id FROM order_reviews",
    ):
        ok, reason = validate_sql_ast(q)
        assert ok is True, f"Expected allowed for {q!r}, got: {reason}"


def test_ensure_db_rejects_plaintext_http(tmp_path, monkeypatch):
    from src import tools

    monkeypatch.setattr(tools, "DB_PATH", tmp_path / "missing.duckdb")
    monkeypatch.setenv("DB_URL", "http://example.com/olist.duckdb")
    with pytest.raises(ValueError, match="https://"):
        tools.ensure_db()
