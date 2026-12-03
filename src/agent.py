from functools import lru_cache
import re
from typing import TypedDict
import uuid
from dotenv import load_dotenv
from langchain_groq import ChatGroq
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from src.tools import get_schema, run_sql

try:
    from langfuse.langchain import CallbackHandler
except ImportError:
    from langfuse.callback import CallbackHandler

load_dotenv()

llm = ChatGroq(model="openai/gpt-oss-120b", temperature=0)
checkpointer = MemorySaver()


class AgentState(TypedDict):
    question: str
    history: list[dict[str, str]]
    sql_query: str
    sql_result: dict
    attempts: int
    max_attempts: int
    final_answer: str


@lru_cache(maxsize=1)
def get_cached_schema() -> str:
    return get_schema()


def clean_sql(raw_text: str) -> str:
    """Strip markdown code fences if the LLM wraps the SQL."""
    match = re.search(r"```(?:sql)?\s*(.*?)```", raw_text, re.DOTALL | re.IGNORECASE)
    return (match.group(1) if match else raw_text).strip()


def generate_sql(state: AgentState) -> dict:
    schema = get_cached_schema()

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
        "Use Conversation Context only if the current question refers to earlier turns "
        "(for example, follow-up filters, pronouns like 'it'/'its', or breakdowns).\n"
        "Return ONLY the SQL query with no explanation.\n\n"
        f"Database Schema:\n{schema}\n\n"
        f"{history_section}"
        f"User Question: {state['question']}\n"
        f"{error_context}"
    )
    response = llm.invoke(prompt)
    return {
        "sql_query": clean_sql(response.content),
        "attempts": state["attempts"] + 1,
    }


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
    graph.add_edge("generate_sql", "execute_sql")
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


def ask(
    question: str,
    max_attempts: int = 3,
    thread_id: str | None = None,
) -> AgentState:
    langfuse_handler = CallbackHandler()
    resolved_thread_id = thread_id or uuid.uuid4().hex
    config = {
        "configurable": {"thread_id": resolved_thread_id},
        "callbacks": [langfuse_handler],
    }
    return agent.invoke(
        {
            "question": question,
            "sql_query": "",
            "sql_result": {},
            "attempts": 0,
            "max_attempts": max_attempts,
            "final_answer": "",
        },
        config=config,
    )
