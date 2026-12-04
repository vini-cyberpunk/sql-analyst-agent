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
import sqlglot
from sqlglot import exp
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
    skip_summarize: bool
    sql_query: str
    sql_result: dict
    attempts: int
    max_attempts: int
    refused: bool
    refusal_retry_used: bool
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
    """Strip reasoning tags and markdown code fences if the LLM wraps the SQL."""
    text = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL | re.IGNORECASE).strip()
    match = re.search(r"```(?:sql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    return (match.group(1) if match else text).strip()


def parse_sql_or_refusal(raw_text: str) -> tuple[bool, str]:
    """Return (is_refusal, cleaned_content)."""
    cleaned = clean_sql(raw_text)
    if cleaned.upper().startswith(REFUSAL_PREFIX):
        reason = cleaned[len(REFUSAL_PREFIX) :].strip()
        return True, reason or "The requested information is not available in the Olist database."
    return False, cleaned


def normalize_how_many_grouped_count(question: str, query: str) -> str:
    """Collapse grouped entity counts to one scalar row when the question asks for a total."""
    normalized_question = question.casefold()
    if not re.match(r"\s*how many\b", normalized_question):
        return query
    if re.search(r"\b(?:by|per|each)\b", normalized_question):
        return query

    try:
        parsed = sqlglot.parse_one(query, read="duckdb")
    except sqlglot.errors.ParseError:
        return query

    if not isinstance(parsed, exp.Select):
        return query
    group = parsed.args.get("group")
    if (
        group is None
        or parsed.args.get("having") is None
        or len(group.expressions) != 1
        or not isinstance(group.expressions[0], exp.Column)
        or not group.expressions[0].name.casefold().endswith("_id")
    ):
        return query

    has_count_projection = any(
        isinstance(node, exp.Count)
        for projection in parsed.expressions
        for node in projection.walk()
    )
    if not has_count_projection:
        return query

    counted_entities = (
        exp.select(exp.alias_(exp.Count(this=exp.Star()), "matching_entities"))
        .from_(parsed.subquery(alias="qualifying_entities"))
    )
    return counted_entities.sql(dialect="duckdb")


def normalize_time_series_revenue_projection(question: str, query: str) -> str:
    """Include monthly revenue when a time-series query only returns a derived value."""
    normalized_question = question.casefold()
    if "revenue" not in normalized_question or not re.search(
        r"\b(?:growth|cumulative|running total)\b", normalized_question
    ):
        return query

    try:
        parsed = sqlglot.parse_one(query, read="duckdb")
    except sqlglot.errors.ParseError:
        return query

    if not isinstance(parsed, exp.Select) or len(parsed.expressions) < 2:
        return query

    from_clause = parsed.args.get("from_")
    with_clause = parsed.args.get("with_")
    if from_clause is None or with_clause is None or not isinstance(from_clause.this, exp.Table):
        return query

    source_name = from_clause.this.name.casefold()
    source_cte = next(
        (
            cte
            for cte in with_clause.expressions
            if cte.alias.casefold() == source_name and isinstance(cte.this, exp.Select)
        ),
        None,
    )
    if source_cte is None:
        return query

    source_columns = {
        projection.alias_or_name.casefold() for projection in source_cte.this.expressions
    }
    if parsed.expressions[0].alias_or_name.casefold() not in source_columns:
        return query

    derived_projections = parsed.expressions[1:]
    derived_aliases = {
        projection.alias_or_name.casefold() for projection in derived_projections
    }
    if "growth" in normalized_question:
        has_derived_output = any(
            "growth" in alias or "change" in alias
            for alias in derived_aliases
        ) or any(
            isinstance(node, exp.Lag)
            for projection in derived_projections
            for node in projection.walk()
        )
    else:
        has_derived_output = any(
            "cumulative" in alias or "running" in alias
            for alias in derived_aliases
        ) or any(
            isinstance(node, exp.Window)
            for projection in derived_projections
            for node in projection.walk()
        )
    if not has_derived_output:
        return query

    derived_columns = {
        column.name.casefold()
        for projection in derived_projections
        for column in projection.find_all(exp.Column)
    }
    selected_columns = set()
    for projection in parsed.expressions:
        expression = projection.this if isinstance(projection, exp.Alias) else projection
        if isinstance(expression, exp.Column):
            selected_columns.add(expression.name.casefold())
        if isinstance(projection, exp.Alias):
            selected_columns.add(projection.alias.casefold())

    metric_names = {
        projection.alias_or_name.casefold()
        for projection in source_cte.this.expressions
    } & {"revenue", "rev", "monthly_revenue", "monthly_rev"}
    missing_metrics = sorted(
        metric_names.intersection(derived_columns).difference(selected_columns),
        key=lambda name: (name not in {"revenue", "monthly_revenue"}, name),
    )
    if not missing_metrics:
        return query

    parsed.expressions.insert(1, exp.column(missing_metrics[0]))
    return parsed.sql(dialect="duckdb")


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

    refusal_context = ""
    if state.get("refused") and state.get("refusal_retry_used"):
        refusal_context = (
            "\nYour previous response refused this request. Re-check the actual schema and business "
            "definitions below. A metric does not need to be pre-defined if it can be calculated from "
            "available columns. Only refuse if a required attribute truly cannot be obtained or derived. "
            "If the data is available, return the read-only SQL query without explanation.\n"
        )

    prompt = (
        "You are an expert DuckDB SQL data analyst.\n"
        "Write a single read-only DuckDB SQL query (SELECT or WITH) to answer the user's question.\n"
        "Core SQL interpretation rules:\n"
        "- Treat revenue as SUM(order_items.price); exclude freight_value unless the user explicitly asks "
        "for freight, GMV, or price plus freight.\n"
        "- Use delivered orders by default for revenue, unless the user explicitly asks for other statuses "
        "or all orders. Preserve this definition in relevant follow-up questions.\n"
        "- For questions asking how many entities satisfy a grouped condition, group and filter the entities "
        "in a CTE or subquery, then COUNT the matching entities in the outer query; do not return one count "
        "per group. The final count query must not GROUP BY unless the user asks for counts by group.\n"
        "- For a count of orders meeting a HAVING condition, select one qualifying order_id per row in a "
        "CTE, then return COUNT(*) from that CTE as one scalar row; never return one count per order.\n"
        "- If a question needs measures from both order_items and order_payments, aggregate each table by "
        "order_id in separate CTEs before joining. Fan-out risk is a reason to pre-aggregate, not to refuse "
        "an answer supported by both tables.\n"
        "- For unique or repeat customer counts, use customers.customer_unique_id as the person-level key, "
        "join orders through customer_id, and count distinct order_id per unique customer. Include all order "
        "statuses unless the user explicitly requests a status filter.\n"
        "- For any ranking question (highest, lowest, top, or most), return both the ranked entity and the "
        "metric/value used to rank it, even if the wording asks which entity wins.\n"
        "- For category, state, or other group rankings, return the requested group and its metric for each "
        "requested group. Do not combine groups into a scalar or average group averages unless the user "
        "explicitly asks for an overall aggregate.\n"
        "- For top-N questions that rank groups by one metric and ask for another, return one row per group "
        "with its label and requested metric; never combine the selected groups into one scalar.\n"
        "- Return only user-facing result columns. Do not expose intermediate/helper values used only to "
        "calculate the requested answer (for example, previous-period values used to calculate growth).\n"
        "- For scalar questions, including follow-ups whose entity is already fixed by conversation context "
        "or a filter, return only the requested scalar unless the user asks for the entity label. Do not "
        "repeat a grouping key for a single filtered entity; include labels for multi-row breakdowns.\n"
        "- For time-series questions that ask for growth or a running total, return the period, its base "
        "metric value, and the derived measure, but not intermediate/helper values used to calculate it.\n"
        "- For average delivery delay, use DATE_DIFF('day', order_estimated_delivery_date, "
        "order_delivered_customer_date) across all delivered orders with both dates present; do not filter "
        "to late deliveries only. Negative delay values represent early deliveries.\n"
        "- Product category names are available in their stored Portuguese values. Return them as stored; "
        "do not refuse a category question unless English translations are explicitly requested.\n"
        "- Classify late delivery by comparing full timestamps directly "
        "(order_delivered_customer_date > order_estimated_delivery_date); do not infer lateness from "
        "DATE_DIFF('day') > 0, which can differ for timestamps within the same calendar day.\n"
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
        f"{refusal_context}"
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
        if not state.get("refusal_retry_used") and state["attempts"] < state["max_attempts"]:
            return "retry"
        return "end"
    return "execute"


def prepare_refusal_retry(state: AgentState) -> dict:
    if state.get("refusal_retry_used"):
        return {}
    return {"refusal_retry_used": True}


def execute_sql(state: AgentState) -> dict:
    query = normalize_how_many_grouped_count(state["question"], state["sql_query"])
    query = normalize_time_series_revenue_projection(state["question"], query)
    result = run_sql(query)
    return {"sql_query": query, "sql_result": result}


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

    if state.get("skip_summarize"):
        answer_text = str(res.get("data", ""))[:300]
    else:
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
    graph.add_node("prepare_refusal_retry", prepare_refusal_retry)
    graph.add_node("execute_sql", execute_sql)
    graph.add_node("summarize_answer", summarize_answer)

    graph.set_entry_point("generate_sql")
    graph.add_conditional_edges(
        "generate_sql",
        route_after_generate,
        {
            "execute": "execute_sql",
            "retry": "prepare_refusal_retry",
            "end": END,
        },
    )
    graph.add_edge("prepare_refusal_retry", "generate_sql")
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
    skip_summarize: bool = False,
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
            "skip_summarize": skip_summarize,
            "sql_query": "",
            "sql_result": {},
            "attempts": 0,
            "max_attempts": max_attempts,
            "refused": False,
            "refusal_retry_used": False,
            "final_answer": "",
        },
        config=config,
    )
