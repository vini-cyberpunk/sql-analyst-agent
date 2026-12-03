# Olist SQL Analyst Agent

[![CI](https://github.com/vini-cyberpunk/sql-analyst-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/vini-cyberpunk/sql-analyst-agent/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-Streamlit-FF4B4B?logo=streamlit&logoColor=white)](https://sql-analyst-agent-colxbgohhpdwvukkzal9qt.streamlit.app/)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

An end-to-end **Text-to-SQL AI Agent** for the Olist Brazilian E-Commerce dataset (~100K orders across 6 relational tables). Ask multi-turn business questions in plain English to get self-corrected DuckDB SQL, tabular results, CSV exports, and automatic Plotly visualizations.

**[Try the Live App](https://sql-analyst-agent-colxbgohhpdwvukkzal9qt.streamlit.app/)**

---

## Architecture

```mermaid
flowchart LR
    UI["Streamlit UI + Plotly + CSV Export"] -->|POST /ask (Docker) / Direct (Cloud)| API["FastAPI Backend"]
    API --> Agent["LangGraph State Machine\n(generate → execute → retry → summarize)"]
    Agent <--> Mem["MemorySaver\n(Multi-turn thread_id)"]
    Agent -->|Groq Inference| LLM["openai/gpt-oss-120b"]
    Agent --> Guard["sqlglot AST Guardrail +\nRead-Only DuckDB"]
    Guard --> DB[("olist.duckdb\n6 Olist Tables")]
    Agent -.->|Traces & Latency| LF["Langfuse Observability"]
```

---

## Key Features

* **Self-Correcting LangGraph Agent:** Executes a `generate → execute → retry → summarize` state machine that feeds DuckDB execution errors back to the LLM for automatic SQL repair (up to 3 attempts).
* **Multi-Turn Conversational Memory:** Uses LangGraph `MemorySaver` with `thread_id` so users can ask follow-up questions (e.g., *"Which category has the highest revenue?"* → *"Show its monthly revenue in 2018"*).
* **AST-Based SQL Safety Guardrails:** Parses every generated query with `sqlglot` to strictly allow single read-only `SELECT` / `WITH` statements, blocking `DROP`, `DELETE`, `UPDATE`, `INSERT`, `ALTER`, `CREATE`, `COPY`, `ATTACH`, and stacked statements—paired with a `read_only=True` DuckDB connection and a 50-row preview cap.
* **Auto Visualization & CSV Export:** Automatically renders Plotly line charts for time-series queries and bar charts for categorical breakdowns, with one-click CSV download.
* **LLM Observability:** Full trace, token, retry, and latency logging via **Langfuse**.
* **Dual Deployment Architecture:** Runs as a containerized **FastAPI + Streamlit** stack via Docker Compose locally, and automatically switches to an in-process direct-agent mode on **Streamlit Community Cloud** with automatic DuckDB download from Hugging Face.

---

## Evaluation & Testing

| Metric | Result |
|---|---|
| **Automated Guardrail & Tool Unit Tests (`pytest`)** | **11 / 11 passing** (CI on every push) |
| **SQL Benchmark Accuracy (`tests/eval.py`)** | **8 / 8 (100%)** execution & value match |
| **Average End-to-End Latency** | **1.61s** |

---

## Tech Stack

* **Orchestration & LLM:** LangGraph, LangChain, Groq (`openai/gpt-oss-120b`)
* **Database & SQL Security:** DuckDB, `sqlglot`
* **Backend & Frontend:** FastAPI, Streamlit, Plotly, Pandas
* **Observability & Tooling:** Langfuse, `uv`, `pytest`, GitHub Actions, Docker Compose

---

## Quick Start

### 1. Local Setup (with `uv`)

```bash
git clone [https://github.com/vini-cyberpunk/sql-analyst-agent.git](https://github.com/vini-cyberpunk/sql-analyst-agent.git)
cd sql-analyst-agent
uv sync --dev
```

Create a `.env` file in the project root:

```env
GROQ_API_KEY=your_groq_api_key
LANGFUSE_PUBLIC_KEY=your_langfuse_public_key
LANGFUSE_SECRET_KEY=your_langfuse_secret_key
LANGFUSE_HOST=[https://cloud.langfuse.com](https://cloud.langfuse.com)
DB_URL=[https://huggingface.co/datasets/vini-cyberpunk/olist-duckdb/resolve/main/olist.duckdb](https://huggingface.co/datasets/vini-cyberpunk/olist-duckdb/resolve/main/olist.duckdb)
```

Run the test suite:

```bash
uv run pytest -v
```

### 2. Run with Docker Compose (FastAPI + Streamlit)

```bash
docker compose up --build
```

* **Streamlit UI:** `http://localhost:8501`
* **FastAPI Docs:** `http://localhost:8000/docs`

### 3. Run Standalone Streamlit (Direct Agent Mode)

```bash
uv run streamlit run src/app.py
```

---

## Project Structure

```text
├── .github/workflows/ci.yml   # GitHub Actions CI (pytest + lightweight DuckDB fixture)
├── src/
│   ├── agent.py               # LangGraph state machine + MemorySaver + Langfuse
│   ├── tools.py               # sqlglot AST guardrails, DuckDB runner, HF auto-download
│   ├── api.py                 # FastAPI service (/ask, /health)
│   └── app.py                 # Streamlit UI, Plotly auto-charts, CSV export
├── tests/
│   ├── test_tools.py          # 11 pytest guardrail & tool unit tests
│   └── eval.py                # Automated Text-to-SQL benchmark
├── docker-compose.yml
├── Dockerfile
├── pyproject.toml
└── requirements.txt
```
