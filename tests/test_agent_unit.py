from src.agent import get_semantic_context, parse_sql_or_refusal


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
