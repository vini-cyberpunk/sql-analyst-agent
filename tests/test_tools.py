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
    ],
)
def test_destructive_queries_blocked(bad_query):
    res = run_sql(bad_query)
    assert res["ok"] is False
    assert "error" in res


def test_invalid_sql_returns_clean_error():
    res = run_sql("SELECT nonexistent_col FROM orders")
    assert res["ok"] is False
    assert "error" in res
