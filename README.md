# Olist SQL Analyst Agent

An end-to-end Text-to-SQL AI Agent that answers natural language business questions over the **Olist Brazilian E-Commerce** dataset (~100k orders across 6 relational tables) with automated SQL generation, read-only safety guardrails, self-correcting retries, observability, and auto-generated Plotly visualizations.

[![CI](https://github.com/vini-cyberpunk/sql-analyst-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/vini-cyberpnk/sql-analyst-agent/actions/workflows/ci.yml)

## Architecture

```mermaid
flowchart LR
    UI["Streamlit UI + Plotly"] -->|POST /ask| API["FastAPI Backend"]
    API --> Agent["LangGraph State Machine\n(generate → execute → retry → summarize)"]
    Agent -->|Groq Inference| LLM["openai/gpt-oss-120b"]
    Agent --> Guard["sqlglot AST Guardrail +\nRead-Only DuckDB"]
    Guard --> DB[("olist.duckdb\n6 Olist Tables")]
    Agent -.->|Traces & Latency| LF["Langfuse Observability"]
```

## Tech Stack
- **Database:** DuckDB (local analytical engine over 6 Olist tables)
- **Agent Orchestration:** LangGraph + Groq (`openai/gpt-oss-120b`)
- **Observability:** Langfuse (full trace, latency, and token logging)
- **Backend & UI:** FastAPI, Pydantic, Streamlit, Plotly
- **Tooling:** Python 3.12, `uv`, `pytest`, Docker Compose

## Safety Guardrails (`src/tools.py`)
- Strict read-only DuckDB connection (`read_only=True`)
- Regex + prefix enforcement allowing only `SELECT` / `WITH` queries and blocking DDL/DML (`DROP`, `DELETE`, `UPDATE`, `INSERT`, `ALTER`, etc.)
- Row truncation cap (50 rows) to prevent LLM context overflow
- Verified by **11/11 passing `pytest` unit & guardrail tests** (`tests/test_tools.py`)

## Evaluation Results (`tests/eval.py`)
Benchmarked across 8 easy-to-hard SQL queries (aggregations, multi-table joins, percentages, time filtering):

| Metric | Score |
| :--- | :---: |
| **Execution Success Rate** | **100.0%** |
| **First-Attempt Pass Rate** | **100.0%** |
| **Value Match Accuracy** | **100.0%** |
| **Average Attempts** | **1.00** |
| **Average Latency** | **1.61s** |

## Quick Start

### Local
```bash
uv sync
uv run python data/load_db.py
uv run uvicorn src.api:app --reload
# In a second terminal:
uv run streamlit run src/app.py
