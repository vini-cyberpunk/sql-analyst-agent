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
    UI["Streamlit UI + Plotly + CSV Export"] -->|POST /ask or Direct| API["FastAPI Backend"]
    API --> Agent["LangGraph State Machine<br/>generate → execute → retry → summarize"]
    Agent <--> Mem["MemorySaver<br/>Multi-turn thread_id"]
    Agent -->|Groq Inference| LLM["openai/gpt-oss-120b"]
    Agent --> Guard["sqlglot AST Guardrail +<br/>Read-Only DuckDB"]
    Guard --> DB[("olist.duckdb<br/>6 Olist Tables")]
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

### 50-case benchmark

The stratified Olist benchmark contains 10 easy, 12 medium, 12 hard, 6 multi-turn, 7 unanswerable, and 3 adversarial cases. The headline grader checks row values without depending on row order, allows extra prediction columns, and compares numeric values with `rel_tol=0.015` and `abs_tol=0.05`. Strict shape separately requires matching column count and column positions; it applies to the 40 answerable SQL cases.

The complete Groq GPT-OSS 20B run used semantic context ON and `max_attempts=3`. The raw model SQL scored **48 / 50 (96%)** with **38 / 40 strict matches**; all refusal and adversarial cases passed. The two misses, H05 and H11, omitted monthly revenue from growth/running-total output.

The agent now uses a deterministic SQL AST normalizer for this case: when a revenue growth or cumulative query omits the base revenue column from its final projection, but the column exists in the source CTE and is referenced by the derived expression, the normalizer adds it. Regrading the same 50 saved model outputs through the current normalizer (no new model calls and no grader changes) yields **50 / 50** with **40 / 40 strict matches**.

| Current-revision GPT-OSS 20B run | Raw model SQL | After current normalizers |
|---|---:|---:|
| Value match | 48 / 50 (96%) | 50 / 50 (100%) |
| Pass@1 / Pass@3 | 38 / 50 / 48 / 50 | 40 / 50 / 50 / 50 |
| SQL execution | 40 / 40 | 40 / 40 |
| Output dimensions | 38 / 40 | 40 / 40 |
| Strict result match | 38 / 40 (95%) | 40 / 40 (100%) |
| Unanswerable / adversarial cases | 10 / 10 | 10 / 10 |
| Average model latency | 13.44s | 13.44s |

The [raw run report](eval/results/groq_oss20b_current_20261205.json) is preserved. The [regraded report](eval/results/groq_oss20b_current_20261205_regraded.json) records the current normalizer and corrected metrics. A separate current-code run with GPT-OSS 120B passed strict matching on all 40 answerable cases, but hit Groq's token quota before the 10 refusal/adversarial cases; it is incomplete and is not combined with the 20B score. See its [partial report](eval/results/groq_oss120b_current_20261205.json).

An earlier Gemini diagnostic run, before the refusal-retry and delivery-delay prompt changes, scored **44 / 50 (88%)**. It exposed false refusals and a multi-turn context failure, so it is historical rather than a result for the current code.

| Latest completed diagnostic run | Result |
|---|---:|
| Value match | 44 / 50 (88%) |
| Pass@1 / Pass@3 | 44 / 50 / 44 / 50 |
| SQL execution on answerable cases | 35 / 40 (87.5%) |
| Output dimensions | 35 / 35 (100%) |
| Strict result match | 34 / 35 (97.1%) |
| Average latency | 3.19s |

This run used Gemini 3.5 Flash Lite, semantic context ON, and `max_attempts=3`. Gemini uses fixed sampling defaults and ignores temperature settings; results may vary across API runs.

### Failure taxonomy

| Raw model SQL issue handled by normalization | Cases | What it revealed |
|---|---|---|
| Missing base metric in time-series output | H05, H11 | The model omitted monthly revenue; the AST normalizer now restores it from the source CTE, producing strict matches. |
| Refusal or adversarial handling | None | All 7 unanswerable and 3 adversarial cases passed. |

Earlier failure patterns:

| Failure | Cases | What it revealed |
|---|---|---|
| False refusal | E04, E06, E10, M06, MT01 | Model sometimes refused answerable questions; refusal handling now gets one bounded schema recheck. |
| Wrong follow-up value | MT02 | MT01's refusal left no category in conversation history, and MT02 guessed an unfiltered revenue total. |

| Run report | Result |
|---|---|
| [Earlier Gemini diagnostic run](eval/results/gemini35_release2_semantic_on.json) | 44/50 before the latest refusal-retry and delivery-delay prompt changes |

Earlier 50/50 and semantic-OFF reports were produced with different prompt versions; they are historical measurements, not controlled results for the current revision. Earlier GPT-OSS and Qwen results are also not directly comparable.

Older H12 failures are historical as well: one GPT-OSS report was graded against a three-column target, while the current gold query expects category and average only; an older Qwen output collapsed the categories into one scalar. H12 passes strict matching in the current GPT-OSS 20B full run and in the current GPT-OSS 120B answerable-case run.

| Historical model reference | Semantic context | Result | Note |
|---|---|---:|---|
| `openai/gpt-oss-120b` | ON | 49 / 50 | Earlier prompt/settings; not directly comparable |
| `qwen/qwen3.8-27b` | ON | 46 / 50 | Earlier prompt/settings; not directly comparable |

### Reproduce the benchmark

Set `GEMINI_API_KEY` in the environment or local `.env` file. It is used by evaluation only; the application continues to use Groq. Never commit API keys or `.env`.

```bash
# Semantic context ON
uv run python -m eval.run_eval --provider gemini --model gemini-3.5-flash-lite \
  --name gemini35_semantic_on --max-attempts 3

# Semantic context OFF (same benchmark, model, and retry budget)
uv run python -m eval.run_eval --provider gemini --model gemini-3.5-flash-lite \
  --name gemini35_semantic_off --no-semantic --max-attempts 3
```

Each completed case is checkpointed to `eval/results/<name>.json`. To continue an interrupted run, repeat its command with `--resume` and the same name/configuration.

### Tests

| Metric | Result |
|---|---|
| **Automated tests (`uv run pytest -q`)** | **24 / 24 passing** |
| **Benchmark gold SQL validation** | **40 / 40 queries execute and return rows** |

---

## Tech Stack

* **Orchestration & LLM:** LangGraph, LangChain, Groq (`openai/gpt-oss-120b`); Gemini is evaluation-only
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
GEMINI_API_KEY=your_gemini_api_key  # optional; evaluation only
LANGFUSE_PUBLIC_KEY=your_langfuse_public_key
LANGFUSE_SECRET_KEY=your_langfuse_secret_key
LANGFUSE_BASE_URL=https://cloud.langfuse.com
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
