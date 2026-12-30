# Olist SQL Analyst Agent

[![CI](https://github.com/vini-cyberpunk/sql-analyst-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/vini-cyberpunk/sql-analyst-agent/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-Streamlit-FF4B4B?logo=streamlit&logoColor=white)](https://olist-text2sql-agent.streamlit.app/)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/Docker-Compose-2496ED?logo=docker&logoColor=white)](https://www.docker.com/)

An analytics app for exploring the Olist Brazilian e-commerce dataset (99.4K orders across six relational tables) using plain-English questions. It generates SQL, validates and executes it against read-only DuckDB, and returns results with follow-up context, charts, and CSV downloads.

**[Try the Live App](https://olist-text2sql-agent.streamlit.app/)**

**Headline Benchmark (`openai/gpt-oss-20b`, 50 cases):** **96% (48/50)** raw value-match accuracy, **100% (40/40)** valid SQL execution, and **100% (10/10)** unanswerable/adversarial refusal accuracy on the verified live run (reaching 50/50 only under an offline deterministic AST-normalizer regrade as post-processing).

---

## Architecture

```mermaid
flowchart LR
    UI["Streamlit UI + Plotly + CSV Export"] -->|POST /ask| API["FastAPI Backend"]
    UI -.->|Standalone Mode| Agent
    API --> Agent["LangGraph State Machine<br/>generate → execute → retry → summarize"]
    Agent <--> Mem["MemorySaver<br/>Multi-turn thread_id"]
    Agent -->|Groq Inference| LLM["openai/gpt-oss-20b"]
    Agent --> Guard["sqlglot AST Guardrail +<br/>Read-Only DuckDB"]
    Guard --> DB[("olist.duckdb<br/>6 Olist Tables")]
    Agent -.->|Traces & Latency| LF["Langfuse Observability"]
```

---

## Key Features

* **Query workflow:** LangGraph generates SQL, applies deterministic AST normalization (`normalize_how_many_grouped_count` and `normalize_time_series_revenue_projection` in `execute_sql()`), executes it, retries within `max_attempts` (including one guarded retry after a refusal), and summarizes the result.
* **Follow-up questions:** LangGraph `MemorySaver` preserves conversation state between related queries.
* **SQL guardrails:** `sqlglot` allows a single read-only `SELECT`, `WITH`, `UNION`, `INTERSECT`, or `EXCEPT` query over the six allowlisted Olist tables and blocks table-valued/introspection functions (`read_*`, `duckdb_*`, `pragma_*`, `glob`, `getenv`, etc.). DuckDB opens in read-only mode with `enable_external_access=False` and `lock_configuration=True`. Query output and CSV downloads are capped at a 50-row preview.
* **Business definitions:** `src/metrics.yaml` documents metrics, join pitfalls, and data the Olist dataset does not contain.
* **Results and tracing:** The Streamlit interface provides Plotly charts and CSV downloads. Langfuse tracing can be enabled through configuration.
* **Deployment options:** Run Streamlit directly or use the FastAPI and Streamlit services with Docker Compose.

---

## Evaluation

The benchmark has 50 cases: 10 easy, 12 medium, 12 hard, 6 multi-turn, 7 unanswerable, and 3 adversarial. Value matching ignores row order, allows extra prediction columns, and uses numeric tolerances. Strict matching checks the 40 answerable cases for the expected row and column shape and positional values.

On the verified live `openai/gpt-oss-20b` run (semantic context enabled, `max_attempts=3`), the agent achieved **96% (48/50) raw value-match accuracy**, **100% (40/40) valid SQL execution**, and **100% (10/10) unanswerable/adversarial refusal accuracy** (**95% (38/40)** strict shape-and-value match). An offline deterministic SQL AST-normalizer regrade over those same saved outputs reaches 50/50 as post-processing rather than the raw live headline.

| Metric | Live Run (`openai/gpt-oss-20b`, Raw SQL) | Offline AST-Normalizer Regrade (Post-Processing) |
|---|---:|---:|
| Value match (all 50 cases) | **96% (48/50)** | 100% (50/50) |
| Valid SQL execution (answerable cases) | **100% (40/40)** | 100% (40/40) |
| Unanswerable & adversarial refusal accuracy | **100% (10/10)** | 100% (10/10) |
| Strict match (answerable cases) | **95% (38/40)** | 100% (40/40) |

The two raw misses (H05 and H11) omitted monthly revenue from growth or running-total results. For these revenue time-series queries, a deterministic SQL AST normalizer adds the base metric to the final projection when it is present in the source CTE and referenced by the derived expression. The normalized scores are an offline regrade of the same saved model outputs—not another model run or a raw model-only score.

The [raw run report](eval/results/groq_oss20b_current_20261205.json) and [regraded report](eval/results/groq_oss20b_current_20261205_regraded.json) are available. A separate GPT-OSS 120B run passed strict matching on all 40 answerable cases, then hit the provider token quota before completing the remaining 10 cases. It is partial and is not included in the 20B results; see the [120B report](eval/results/groq_oss120b_current_20261205.json).

### Reproduce the benchmark

Set `GROQ_API_KEY` in your environment or local `.env` file, then run:

```bash
uv run python -m eval.run_eval \
  --provider groq \
  --model openai/gpt-oss-20b \
  --name my_run \
  --max-attempts 3
```

Completed cases are checkpointed under `eval/results/`. To continue an interrupted run, add `--resume` and use the same name and settings. Do not commit API keys or `.env` files.

### Scope and limitations

- **Schema boundary:** The agent is scoped to the six-table Olist dataset. Unavailable data—including profit, customer demographics, marketing spend, and seller location—is documented in `src/metrics.yaml` and refused when requested.
- **Benchmark coverage:** The fixed 50-case suite includes 40 answerable SQL cases (plus 7 unanswerable and 3 adversarial SQL cases). All 40 gold queries execute and return rows; `uv run pytest -q` passes 39 tests (including 13 DuckDB security tests).
- **Model coverage:** The GPT-OSS 20B run covers all 50 cases. The separate GPT-OSS 120B run passed strict matching on all 40 answerable cases before the provider token quota stopped it.

---

## Tech Stack

* **Agent and models:** LangGraph, LangChain, Groq; Gemini provider available for evaluation
* **Data and SQL validation:** DuckDB, `sqlglot`, YAML metric definitions
* **Application:** FastAPI, Streamlit, Plotly, Pandas
* **Tracing and delivery:** Langfuse, `uv`, pytest, GitHub Actions, Docker Compose

---

## Quick Start

### 1. Local Setup (with `uv`)

```bash
git clone https://github.com/vini-cyberpunk/sql-analyst-agent.git
cd sql-analyst-agent
uv sync --dev
```

Create a `.env` file in the project root:

```env
GROQ_API_KEY=your_groq_api_key
LANGFUSE_PUBLIC_KEY=your_langfuse_public_key
LANGFUSE_SECRET_KEY=your_langfuse_secret_key
LANGFUSE_BASE_URL=https://cloud.langfuse.com
DB_URL=https://huggingface.co/datasets/vini-cyberpunk/olist-duckdb/resolve/main/olist.duckdb
```

Langfuse credentials are optional. Set `GEMINI_API_KEY` only if you plan to run evaluations with the Gemini provider.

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
│   ├── metrics.yaml           # Business metric definitions and unavailable-data boundaries
│   ├── tools.py               # sqlglot AST guardrails, DuckDB runner, HF auto-download
│   ├── api.py                 # FastAPI service (/ask, /health)
│   └── app.py                 # Streamlit UI, Plotly auto-charts, CSV export
├── tests/
│   ├── test_tools.py          # SQL guardrail & tool tests
│   ├── test_agent_unit.py     # Agent behavior tests
│   └── test_eval_runner.py    # Benchmark grading/checkpoint tests
├── eval/
│   ├── benchmark_suite.py     # Stratified 50-case benchmark
│   ├── run_eval.py            # Runner, grading, resume, and regrade
│   └── gemini_provider.py     # Evaluation-only Gemini adapter
├── docker-compose.yml
├── Dockerfile
├── pyproject.toml
└── requirements.txt
```
