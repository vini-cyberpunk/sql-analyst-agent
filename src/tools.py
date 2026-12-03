import json
import re
from pathlib import Path
import duckdb

DB_PATH = Path("data/olist.duckdb")

FORBIDDEN_PATTERN = re.compile(
    r"\b(DROP|DELETE|UPDATE|INSERT|ALTER|CREATE|TRUNCATE|ATTACH|COPY|EXPORT|IMPORT)\b",
    re.IGNORECASE,
)


def get_schema() -> str:
    """Return table names, columns, types, and 2 sample rows per table."""
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        tables = [row[0] for row in con.execute("SHOW TABLES").fetchall()]
        schema_parts = []
        for table in tables:
            cols = con.execute(f"DESCRIBE {table}").fetchall()
            col_desc = ", ".join(f"{c[0]} ({c[1]})" for c in cols)
            sample = con.execute(f"SELECT * FROM {table} LIMIT 2").fetchdf()
            schema_parts.append(
                f"Table: {table}\nColumns: {col_desc}\nSample rows:\n{sample.to_string(index=False)}"
            )
        return "\n\n---\n\n".join(schema_parts)
    finally:
        con.close()


def run_sql(query: str, max_rows: int = 50) -> dict:
    """Execute a read-only SQL query against olist.duckdb with safety guardrails."""
    cleaned = query.strip().rstrip(";")

    if not cleaned.upper().startswith(("SELECT", "WITH")):
        return {
            "ok": False,
            "error": "Only SELECT or WITH (CTE) queries are allowed.",
        }

    if FORBIDDEN_PATTERN.search(cleaned):
        return {
            "ok": False,
            "error": "Query blocked: write or DDL operations are not permitted.",
        }

    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        df = con.execute(cleaned).fetchdf()
        truncated = len(df) > max_rows
        preview_df = df.head(max_rows)
        return {
            "ok": True,
            "row_count": len(df),
            "truncated": truncated,
            "columns": list(preview_df.columns),
            "data": preview_df.to_markdown(index=False),
            "records": json.loads(preview_df.to_json(orient="records", date_format="iso")),
        }
    except Exception as e:
        return {"ok": False, "error": str(e)}
    finally:
        con.close()


if __name__ == "__main__":
    print("=== 1. SCHEMA PREVIEW (first 500 chars) ===")
    print(get_schema()[:500], "...\n")

    print("=== 2. VALID QUERY TEST ===")
    res = run_sql("SELECT order_status, COUNT(*) AS cnt FROM orders GROUP BY 1 ORDER BY 2 DESC")
    print(res["data"] if res["ok"] else res["error"], "\n")

    print("=== 3. GUARDRAIL TEST (should be blocked) ===")
    print(run_sql("DROP TABLE orders"))
