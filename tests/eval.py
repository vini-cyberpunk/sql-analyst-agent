import json
import time
from pathlib import Path
from src.agent import ask
from src.tools import run_sql

BENCHMARK = [
    {
        "id": "q1_order_count",
        "difficulty": "easy",
        "question": "How many total orders are in the database?",
        "expected_sql": "SELECT COUNT(*) AS cnt FROM orders",
    },
    {
        "id": "q2_top_state",
        "difficulty": "easy",
        "question": "Which single customer state has the highest number of customers?",
        "expected_sql": "SELECT customer_state FROM customers GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 1",
    },
    {
        "id": "q3_payment_types",
        "difficulty": "easy",
        "question": "What is the most common payment type by number of payment records?",
        "expected_sql": "SELECT payment_type FROM order_payments GROUP BY 1 ORDER BY COUNT(*) DESC LIMIT 1",
    },
    {
        "id": "q4_avg_review",
        "difficulty": "easy",
        "question": "What is the overall average review score across all reviews (rounded to 2 decimals)?",
        "expected_sql": "SELECT ROUND(AVG(review_score), 2) AS avg_score FROM order_reviews",
    },
    {
        "id": "q5_top_category_revenue",
        "difficulty": "medium",
        "question": "Which single product category has the highest total item price (excluding freight)?",
        "expected_sql": """
            SELECT p.product_category_name
            FROM order_items oi
            JOIN products p ON oi.product_id = p.product_id
            GROUP BY 1
            ORDER BY SUM(oi.price) DESC
            LIMIT 1
        """,
    },
    {
        "id": "q6_delivered_pct",
        "difficulty": "medium",
        "question": "What percentage of total orders have status 'delivered' (rounded to 2 decimals)?",
        "expected_sql": """
            SELECT ROUND(100.0 * SUM(CASE WHEN order_status = 'delivered' THEN 1 ELSE 0 END) / COUNT(*), 2) AS pct
            FROM orders
        """,
    },
    {
        "id": "q7_2018_orders",
        "difficulty": "medium",
        "question": "How many orders were purchased in the year 2018?",
        "expected_sql": "SELECT COUNT(*) AS cnt FROM orders WHERE EXTRACT(YEAR FROM order_purchase_timestamp) = 2018",
    },
    {
        "id": "q8_multi_table_state_rev",
        "difficulty": "hard",
        "question": "Which customer state generated the highest total payment value?",
        "expected_sql": """
            SELECT c.customer_state
            FROM order_payments op
            JOIN orders o ON op.order_id = o.order_id
            JOIN customers c ON o.customer_id = c.customer_id
            GROUP BY 1
            ORDER BY SUM(op.payment_value) DESC
            LIMIT 1
        """,
    },
]


def extract_scalar(records: list[dict]) -> str:
    """Extract the first value from a 1-row result for simple value comparison."""
    if not records:
        return ""
    first_val = next(iter(records[0].values()))
    if isinstance(first_val, float):
        return f"{first_val:.2f}"
    return str(first_val).strip().lower()


def run_eval() -> None:
    results = []
    for item in BENCHMARK:
        expected_res = run_sql(item["expected_sql"])
        expected_val = extract_scalar(expected_res.get("records", []))

        t0 = time.perf_counter()
        out = ask(item["question"])
        latency = round(time.perf_counter() - t0, 2)

        sql_res = out.get("sql_result", {})
        executed_ok = bool(sql_res.get("ok"))
        actual_val = extract_scalar(sql_res.get("records", [])) if executed_ok else ""
        # Match if exact scalar matches OR expected value appears in the final answer
        value_match = executed_ok and (
            actual_val == expected_val
            or expected_val in out.get("final_answer", "").lower().replace(",", "")
        )

        row = {
            "id": item["id"],
            "difficulty": item["difficulty"],
            "executed_ok": executed_ok,
            "first_attempt": executed_ok and out["attempts"] == 1,
            "value_match": value_match,
            "attempts": out["attempts"],
            "latency_s": latency,
            "expected": expected_val,
            "actual": actual_val,
        }
        results.append(row)
        status = "PASS" if value_match else "FAIL"
        print(
            f"[{status}] {item['id']:<25} | attempts={row['attempts']} | "
            f"latency={latency:>5.2f}s | expected={expected_val} | actual={actual_val}"
        )
        time.sleep(2)  # Avoid hitting Groq free-tier RPM limits

    total = len(results)
    exec_rate = sum(r["executed_ok"] for r in results) / total * 100
    first_try = sum(r["first_attempt"] for r in results) / total * 100
    val_acc = sum(r["value_match"] for r in results) / total * 100
    avg_lat = sum(r["latency_s"] for r in results) / total
    avg_att = sum(r["attempts"] for r in results) / total

    print("\n=== EVALUATION SUMMARY ===")
    print(f"Total Questions       : {total}")
    print(f"Execution Success     : {exec_rate:.1f}%")
    print(f"First-Attempt Pass    : {first_try:.1f}%")
    print(f"Value Match Accuracy  : {val_acc:.1f}%")
    print(f"Average Attempts      : {avg_att:.2f}")
    print(f"Average Latency       : {avg_lat:.2f}s")

    out_path = Path("tests/eval_results.json")
    out_path.write_text(json.dumps(results, indent=2))
    print(f"\nSaved detailed results to {out_path}")


if __name__ == "__main__":
    run_eval()
