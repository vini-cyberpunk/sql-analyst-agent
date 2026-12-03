import json
import os
import urllib.request
from pathlib import Path
import duckdb
import sqlglot
from sqlglot import exp

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "olist.duckdb"

BLOCKED_AST_NODES = (
    exp.Drop,
    exp.Delete,
    exp.Update,
    exp.Insert,
    exp.Alter,
    exp.Create,
    exp.Copy,
    exp.Attach,
    exp.Command,
)


def _get_db_url() -> str:
    url = os.getenv("DB_URL", "").strip()
    if url:
        return url
    try:
        import streamlit as st

        return str(st.secrets.get("DB_URL", "")).strip()
    except Exception:
        return ""


def ensure_db() -> None:
    """Download olist.duckdb from DB_URL if it is not present locally."""
    if DB_PATH.exists():
        return
    db_url = _get_db_url()
    if not db_url:
        raise FileNotFoundError(
            f"{DB_PATH} not found and DB_URL is not set in environment or Streamlit secrets."
        )
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = DB_PATH.with_suffix(".duckdb.tmp")
    urllib.request.urlretrieve(db_url, tmp_path)
    tmp_path.replace(DB_PATH)


def get_schema() -> str:
    """Return table names, columns, types, and 2 sample rows per table."""
    ensure_db()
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


def validate_sql_ast(query: str) -> tuple[bool, str]:
    """Validate that a query is a single read-only SELECT or WITH statement via AST."""
    cleaned = query.strip()
    if not cleaned:
        return False, "Empty SQL query."

    try:
        statements = sqlglot.parse(cleaned, read="duckdb")
    except sqlglot.errors.ParseError as exc:
        return False, f"SQL parse error: {exc}"

    valid_stmts = [stmt for stmt in statements if stmt is not None]
    if len(valid_stmts) != 1:
        return False, "Only a single read-only SELECT or WITH query is permitted."

    stmt = valid_stmts[0]
    if not isinstance(stmt, (exp.Select, exp.With)):
        return False, "Only SELECT or WITH (CTE) queries are allowed."

    for node in stmt.walk():
        if isinstance(node, BLOCKED_AST_NODES):
            return False, f"Query blocked: {type(node).__name__} operations are not permitted."

    return True, ""


def run_sql(query: str, max_rows: int = 50) -> dict:
    """Execute a read-only SQL query against olist.duckdb with AST safety guardrails."""
    ensure_db()
    is_valid, reason = validate_sql_ast(query)
    if not is_valid:
        return {"ok": False, "error": reason}

    safe_sql = query.strip().rstrip(";")
    con = duckdb.connect(str(DB_PATH), read_only=True)
    try:
        df = con.execute(safe_sql).fetchdf()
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
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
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
