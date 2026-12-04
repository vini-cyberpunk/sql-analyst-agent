from datetime import date
from types import SimpleNamespace

import duckdb
import src.agent as agent_module
from src.agent import (
    AgentState,
    generate_sql,
    get_semantic_context,
    parse_sql_or_refusal,
    route_after_generate,
)


def _agent_state() -> AgentState:
    return {
        "question": "",
        "history": [],
        "model": "test-model",
        "use_semantic_layer": True,
        "skip_summarize": False,
        "sql_query": "",
        "sql_result": {},
        "attempts": 0,
        "max_attempts": 3,
        "refused": False,
        "refusal_retry_used": False,
        "final_answer": "",
    }


def test_semantic_layer_loads_key_definitions():
    ctx = get_semantic_context()
    assert "order_status = 'delivered'" in ctx
    assert "customer_unique_id" in ctx
    assert "Unavailable Data" in ctx


def test_parse_refusal_response():
    is_refusal, msg = parse_sql_or_refusal("CANNOT_ANSWER: Profit margin is not in the schema.")
    assert is_refusal is True
    assert "Profit margin" in msg


def test_parse_fenced_sql_is_not_refusal():
    is_refusal, sql = parse_sql_or_refusal("```sql\nSELECT COUNT(*) FROM orders;\n```")
    assert is_refusal is False
    assert sql == "SELECT COUNT(*) FROM orders;"


def test_core_sql_rules_are_present_without_semantic_layer(monkeypatch):
    class CapturingLLM:
        prompt = ""

        def invoke(self, prompt):
            self.prompt = prompt
            return SimpleNamespace(content="SELECT 1")

    llm = CapturingLLM()
    monkeypatch.setattr(agent_module, "get_cached_schema", lambda: "orders schema")
    monkeypatch.setattr(agent_module, "get_llm", lambda _: llm)

    state = _agent_state()
    state["question"] = "How many delivered orders used multiple payment types?"
    state["use_semantic_layer"] = False
    generate_sql(state)

    assert "Treat revenue as SUM(order_items.price)" in llm.prompt
    assert "Preserve this definition in relevant follow-up questions" in llm.prompt
    assert "COUNT the matching entities in the outer query" in llm.prompt
    assert "The final count query must not GROUP BY" in llm.prompt
    assert "return COUNT(*) from that CTE as one scalar row" in llm.prompt
    assert "Fan-out risk is a reason to pre-aggregate, not to refuse" in llm.prompt
    assert "use customers.customer_unique_id as the person-level key" in llm.prompt
    assert "Include all order statuses unless the user explicitly requests a status filter" in llm.prompt
    assert "return both the ranked entity and the metric/value" in llm.prompt
    assert "Do not combine groups into a scalar" in llm.prompt
    assert "return the period, its base metric value" in llm.prompt
    assert "Do not expose intermediate/helper values" in llm.prompt
    assert "return only the requested scalar unless the user asks for the entity label" in llm.prompt
    assert "but not intermediate/helper values used to calculate it" in llm.prompt
    assert "do not filter to late deliveries only" in llm.prompt
    assert "Negative delay values represent early deliveries" in llm.prompt
    assert "return one row per group" in llm.prompt
    assert "comparing full timestamps directly" in llm.prompt
    assert "Product category names are available in their stored Portuguese values" in llm.prompt


def test_how_many_having_query_returns_one_total_row():
    grouped_query = """
        SELECT COUNT(DISTINCT order_id) AS matching_orders
        FROM (VALUES
            (1, 'credit_card'), (1, 'voucher'),
            (2, 'credit_card'), (2, 'boleto')
        ) AS payments(order_id, payment_type)
        GROUP BY order_id
        HAVING COUNT(DISTINCT payment_type) > 1
    """
    normalized_query = agent_module.normalize_how_many_grouped_count(
        "How many orders used multiple payment types?",
        grouped_query,
    )
    connection = duckdb.connect(":memory:")
    try:
        rows = connection.execute(normalized_query).fetchall()
    finally:
        connection.close()

    assert rows == [(2,)]
    assert agent_module.normalize_how_many_grouped_count(
        "How many orders used multiple payment types by state?",
        grouped_query,
    ) == grouped_query


def test_time_series_revenue_projection_includes_missing_base_metric():
    cases = [
        (
            "Calculate the month-over-month revenue growth percentage.",
            """
                WITH monthly_rev AS (
                    SELECT month, revenue FROM (VALUES
                        (DATE '2020-01-01', 100.0),
                        (DATE '2020-02-01', 120.0)
                    ) AS monthly(month, revenue)
                ), growth AS (
                    SELECT month, revenue,
                           LAG(revenue) OVER (ORDER BY month) AS prev_rev
                    FROM monthly_rev
                )
                SELECT month,
                       ROUND((revenue - prev_rev) / prev_rev * 100, 2) AS growth_percent
                FROM growth
                ORDER BY month
            """,
            [
                (date(2020, 1, 1), 100.0, None),
                (date(2020, 2, 1), 120.0, 20.0),
            ],
        ),
        (
            "Show the cumulative running total monthly revenue.",
            """
                WITH monthly_rev AS (
                    SELECT month, revenue FROM (VALUES
                        (DATE '2020-01-01', 100.0),
                        (DATE '2020-02-01', 120.0)
                    ) AS monthly(month, revenue)
                )
                SELECT month,
                       ROUND(SUM(revenue) OVER (ORDER BY month), 2) AS cumulative_revenue
                FROM monthly_rev
                ORDER BY month
            """,
            [
                (date(2020, 1, 1), 100.0, 100.0),
                (date(2020, 2, 1), 120.0, 220.0),
            ],
        ),
    ]

    connection = duckdb.connect(":memory:")
    try:
        for question, query, expected_rows in cases:
            normalized_query = agent_module.normalize_time_series_revenue_projection(
                question, query
            )
            assert connection.execute(normalized_query).fetchall() == expected_rows
            assert (
                agent_module.normalize_time_series_revenue_projection(
                    question, normalized_query
                )
                == normalized_query
            )
        assert (
            agent_module.normalize_time_series_revenue_projection(
                "Show monthly orders by date.", cases[0][1]
            )
            == cases[0][1]
        )
    finally:
        connection.close()


def test_refusal_gets_one_schema_recheck(monkeypatch):
    class CapturingLLM:
        prompt = ""

        def invoke(self, prompt):
            self.prompt = prompt
            return SimpleNamespace(content="SELECT AVG(review_score) FROM order_reviews")

    llm = CapturingLLM()
    monkeypatch.setattr(agent_module, "get_cached_schema", lambda: "order_reviews schema")
    monkeypatch.setattr(agent_module, "get_llm", lambda _: llm)

    state = _agent_state()
    state["question"] = "What is the average review score?"
    state["sql_result"] = {"ok": True, "refused": True}
    state["attempts"] = 1
    state["refused"] = True
    state["refusal_retry_used"] = True
    result = generate_sql(state)

    assert "A metric does not need to be pre-defined" in llm.prompt
    assert result["sql_query"] == "SELECT AVG(review_score) FROM order_reviews"
    assert result["refused"] is False
    first_refusal = _agent_state()
    first_refusal["refused"] = True
    first_refusal["attempts"] = 1
    assert route_after_generate(first_refusal) == "retry"
    assert agent_module.prepare_refusal_retry(first_refusal) == {
        "refusal_retry_used": True
    }

    second_refusal = _agent_state()
    second_refusal["refused"] = True
    second_refusal["refusal_retry_used"] = True
    second_refusal["attempts"] = 2
    assert route_after_generate(second_refusal) == "end"

    exhausted_attempts = _agent_state()
    exhausted_attempts["refused"] = True
    exhausted_attempts["attempts"] = 1
    exhausted_attempts["max_attempts"] = 1
    assert route_after_generate(exhausted_attempts) == "end"
