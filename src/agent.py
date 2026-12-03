import re
from typing import TypedDict
from dotenv import load_dotenv
from langchain_groq import ChatGroq
from langgraph.graph import StateGraph, END
from src.tools import get_schema, run_sql

try:
    from langfuse.langchain import CallbackHandler
except ImportError:
    from langfuse.callback import CallbackHandler

load_dotenv()

llm = ChatGroq(model="openai/gpt-oss-120b", temperature=0)
SCHEMA = get_schema()


class AgentState(TypedDict):
    question: str
    sql_query: str
    sql_result: dict
    attempts: int
    max_attempts: int
    final_answer: str


def clean_sql(raw_text: str) -> str:
    """Strip markdown code fences if the LLM wraps the SQL."""
    match = re.search(r"```(?:sql)?\s*(.*?)```", raw_text, re.DOTALL | re.IGNORECASE)
    return (match.group(1) if match else raw_text).strip()


def generate_sql(state: AgentState) -> dict:
    error_context = ""
    if state.get("sql_result") and not state["sql_result"].get("ok"):
        error_context = (
            f"\nYour previous SQL query:\n{state['sql_query']}\n"
            f"Failed with this DuckDB error:\n{state['sql_result']['error']}\n"
            "Fix the query and try again."
        )

    prompt = f"""You are an expert DuckDB SQL data analyst.
Write a single read-only DuckDB SQL query (SELECT or WITH) to answer the user's question.
Return ONLY the SQL query—no explanation.

Database Schema:
{SCHEMA}

User Question: {state['question']}
{error_context}
"""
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
            "final_answer": f"Could not answer after {state['attempts']} attempts. Last error: {res.get('error')}"
        }

    prompt = f"""You are a senior business data analyst.
Answer the user's question clearly and concisely using ONLY the SQL query result below.

User Question: {state['question']}
SQL Used:
{state['sql_query']}

Query Result ({res['row_count']} total rows):
{res['data']}
"""
    response = llm.invoke(prompt)
    return {"final_answer": response.content}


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
    return graph.compile()


agent = build_agent()


def ask(question: str, max_attempts: int = 3) -> AgentState:
    langfuse_handler = CallbackHandler()
    result = agent.invoke(
        {
            "question": question,
            "sql_query": "",
            "sql_result": {},
            "attempts": 0,
            "max_attempts": max_attempts,
            "final_answer": "",
        },
        config={"callbacks": [langfuse_handler]},
    )
    return result

if __name__ == "__main__":
    q = "What are the top 5 product categories by total revenue, and what is their average review score?"
    print(f"Question: {q}\n")
    out = ask(q)
    print(f"--- Attempts: {out['attempts']} ---")
    print(f"--- SQL Used ---\n{out['sql_query']}\n")
    print(f"--- Final Answer ---\n{out['final_answer']}")
