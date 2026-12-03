from functools import lru_cache
import os
from pathlib import Path
import re
from typing import TypedDict
import uuid
from dotenv import load_dotenv
from langchain_groq import ChatGroq
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
import yaml
from src.tools import get_schema, run_sql

try:
    from langfuse.langchain import CallbackHandler
except ImportError:
    from langfuse.callback import CallbackHandler

load_dotenv()

DEFAULT_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
METRICS_PATH = Path(__file__).resolve().parent / "metrics.yaml"
REFUSAL_PREFIX = "CANNOT_ANSWER:"

checkpointer = MemorySaver()


class AgentState(TypedDict):
    question: str
    history: list[dict[str, str]]
    model: str
    use_semantic_layer: bool
    sql_query: str
    sql_result: dict
    attempts: int
    max_attempts: int
    refused: bool
    final_answer: str


@lru_cache(maxsize=8)
def get_llm(model_name: str) -> ChatGroq:
    return ChatGroq(model=model_name, temperature=0)


@lru_cache(maxsize=1)
def get_cached_schema() -> str:
    return get_schema()


@lru_cache(maxsize=1)
def get_semantic_context() -> str:
    """Load business metric definitions and schema boundaries from metrics.yaml."""
    if not METRICS_PATH.exists():
        return ""
    data = yaml.safe_load(METRICS_PATH.read_text(encoding="utf-8")) or {}

    lines = ["Business Metric Definitions (follow strictly unless user specifies otherwise):"]
    for name, spec in data.get("metrics", {}).items():
        line = f"- {name}: {spec.get('definition', '')}"
        if spec.get("default_filter"):
            line += f" | Filter: {spec['default_filter']}"
        if spec.get("notes"):
            line += f" | Note: {spec['notes']}"
        lines.append(line)

    quirks = data.get("data_quirks", [])
    if quirks:
        lines.append("\nSchema Quirks:")
        lines.extend(f"- {q}" for q in quirks)

    unavailable = data.get("unavailable_data", [])
    if unavailable:
        lines.append("\nUnavailable Data (MUST refuse with CANNOT_ANSWER if requested):")
        lines.extend(f"- {u}" for u in unavailable)

    return "\n".join(lines)


def clean_sql(raw_text: str) -> str:
    """Strip markdown code fences if the LLM wraps the SQL."""
    match = re.search(r"```(?:sql)?\s*(.*?)```", raw_text, re.DOTALL | re.IGNORECASE)
    return (match.group(1) if match else raw_text).strip()


def parse_sql_or_refusal(raw_text: str) -> tuple[bool, str]:
    """Return (is_refusal, cleaned_content)."""
    cleaned = clean_sql(raw_text)
    if cleaned.upper().startswith(REFUSAL_PREFIX):
        reason = cleaned[len(REFUSAL_PREFIX) :].strip()
        return True, reason or "The requested information is not available in the Olist database."
    return False, cleaned


def generate_sql(state: AgentState) -> dict:
    schema = get_cached_schema()
    llm = get_llm(state.get("model") or DEFAULT_MODEL)

    semantic_section = ""
    if state.get("use_semantic_layer", True):
        semantic_text = get_semantic_context()
        if semantic_text:
            semantic_section = f"{semantic_text}\n\n"

    history_blocks = []
    for turn in state.get("history", [])[-3:]:
        history_blocks.append(
            f"Previous Question: {turn['question']}\n"
            f"Previous SQL:\n{turn['sql']}\n"
            f"Previous Answer: {turn['answer']}"
        )
    history_section = ""
    if history_blocks:
        history_section = "Conversation Context:\n" + "\n\n".join(history_blocks) + "\n\n"

    error_context = ""
    if state.get("sql_result") and not state["sql_result"].get("ok"):
        error_context = (
            f"\nYour previous SQL query:\n{state['sql_query']}\n"
            f"Failed with this DuckDB error:\n{state['sql_result']['error']}\n"
            "Fix the query and try again."
        )

    prompt = (
        "You are an expert DuckDB SQL data analyst.\n"
        "Write a single read-only DuckDB SQL query (SELECT or WITH) to answer the user's question.\n"
        "CRITICAL REFUSAL RULE: If the question asks for columns, tables, or concepts that do NOT exist "
        "in the Database Schema (for example: profit/cost/margin, customer age/gender/email, seller state/city, "
        "inventory/stock, or modifying/deleting data), DO NOT guess or invent proxy columns. "
        f"Instead, reply with a single line starting with `{REFUSAL_PREFIX}` followed by a brief, concrete explanation "
        "of what data is missing.\n"
        "Use Conversation Context only if the current question refers to earlier turns "
        "(for example, follow-up filters, pronouns like 'it'/'its', or breakdowns).\n"
        "Otherwise, return ONLY the SQL query with no explanation.\n\n"
        f"Database Schema:\n{schema}\n\n"
        f"{semantic_section}"
        f"{history_section}"
        f"User Question: {state['question']}\n"
        f"{error_context}"
    )

    response = llm.invoke(prompt)
    is_refusal, content = parse_sql_or_refusal(response.content)

    if is_refusal:
        return {
            "sql_query": "",
            "refused": True,
            "attempts": state["attempts"] + 1,
            "sql_result": {
                "ok": True,
                "refused": True,
                "row_count": 0,
                "columns": [],
                "data": "",
                "records": [],
            },
            "final_answer": f"Cannot answer from this database: {content}",
        }

    return {
        "sql_query": content,
        "refused": False,
        "attempts": state["attempts"] + 1,
    }


def route_after_generate(state: AgentState) -> str:
    if state.get("refused"):
        return "end"
    return "execute"


def execute_sql(state: AgentState) -> dict:
    result = run_sql(state["sql_query"])
    return {"sql_result": result}


def should_retry(state: AgentState) -> str:
    if state["sql_result"].get("ok"):
        return "summarize"
    if state["attempts"] < state["max_attempts"]:
        return "retry"
    return "summarize"


def summarize_answer(state: AgentState) -> dict:
    res = state["sql_result"]
    if not res.get("ok"):
        return {
            "final_answer": (
                f"Could not answer after {state['attempts']} attempts. "
                f"Last error: {res.get('error')}"
            )
        }

    llm = get_llm(state.get("model") or DEFAULT_MODEL)
    prompt = (
        "You are a senior business data analyst.\n"
        "Answer the user's question clearly and concisely using ONLY the SQL query result below.\n\n"
        f"User Question: {state['question']}\n"
        f"SQL Used:\n{state['sql_query']}\n\n"
        f"Query Result ({res['row_count']} total rows):\n"
        f"{res['data']}\n"
    )
    response = llm.invoke(prompt)
    answer_text = response.content

    updated_history = list(state.get("history", []))
    updated_history.append(
        {
            "question": state["question"],
            "sql": state["sql_query"],
            "answer": answer_text[:300],
        }
    )
    return {
        "final_answer": answer_text,
        "history": updated_history[-6:],
    }


def build_agent():
    graph = StateGraph(AgentState)
    graph.add_node("generate_sql", generate_sql)
    graph.add_node("execute_sql", execute_sql)
    graph.add_node("summarize_answer", summarize_answer)

    graph.set_entry_point("generate_sql")
    graph.add_conditional_edges(
        "generate_sql",
        route_after_generate,
        {
            "execute": "execute_sql",
            "end": END,
        },
    )
    graph.add_edge("generate_sql", "execute_sql") if False else None
    graph.add_conditional_edges(
        "execute_sql",
        should_retry,
        {
            "retry": "generate_sql",
            "summarize": "summarize_answer",
        },
    )
    graph.add_edge("summarize_answer", END)
    return graph.compile(checkpointer=checkpointer)


agent = build_agent()


def _build_callbacks(enable_tracing: bool) -> list:
    if not enable_tracing:
        return []
    if not (os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY")):
        return []
    return [CallbackHandler()]


def ask(
    question: str,
    max_attempts: int = 3,
    thread_id: str | None = None,
    model: str | None = None,
    use_semantic_layer: bool = True,
    enable_tracing: bool = True,
) -> AgentState:
    resolved_thread_id = thread_id or uuid.uuid4().hex
    config = {
        "configurable": {"thread_id": resolved_thread_id},
        "callbacks": _build_callbacks(enable_tracing),
    }
    return agent.invoke(
        {
            "question": question,
            "model": model or DEFAULT_MODEL,
            "use_semantic_layer": use_semantic_layer,
            "sql_query": "",
            "sql_result": {},
            "attempts": 0,
            "max_attempts": max_attempts,
            "refused": False,
            "final_answer": "",
        },
        config=config,
    )
