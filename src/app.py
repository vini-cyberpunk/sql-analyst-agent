import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pandas as pd
import plotly.express as px
import requests
import streamlit as st

API_URL = os.getenv("API_URL", "").strip()

st.set_page_config(page_title="SQL Analyst Agent", page_icon="📊", layout="wide")

if "thread_id" not in st.session_state:
    st.session_state["thread_id"] = uuid.uuid4().hex
if "chat_history" not in st.session_state:
    st.session_state["chat_history"] = []


def run_query(question: str, thread_id: str) -> dict:
    """Use FastAPI when API_URL is set (Docker); otherwise call LangGraph agent directly."""
    if API_URL:
        resp = requests.post(
            API_URL,
            json={"question": question, "thread_id": thread_id},
            timeout=60,
        )
        resp.raise_for_status()
        return resp.json()

    from src.agent import ask

    out = ask(question, thread_id=thread_id)
    res = out.get("sql_result", {})
    return {
        "thread_id": thread_id,
        "question": out["question"],
        "sql_query": out["sql_query"],
        "attempts": out["attempts"],
        "ok": res.get("ok", False),
        "row_count": res.get("row_count", 0),
        "columns": res.get("columns", []),
        "data_markdown": res.get("data", ""),
        "records": res.get("records", []),
        "final_answer": out["final_answer"],
        "error": res.get("error"),
    }


st.title("📊 Olist SQL Analyst Agent")
st.caption("Ask multi-turn business questions in plain English. Powered by DuckDB + LangGraph + Groq.")

with st.sidebar:
    st.header("Session")
    st.caption(f"Thread ID: `{st.session_state['thread_id'][:8]}`")
    if st.button("New Conversation", use_container_width=True):
        st.session_state["thread_id"] = uuid.uuid4().hex
        st.session_state["chat_history"] = []
        st.session_state["question"] = ""
        st.rerun()

    st.divider()
    st.header("Try an example")
    examples = [
        "What are the top 5 product categories by total revenue and their average review score?",
        "Show monthly order count and total revenue for 2017 and 2018.",
        "Which 5 customer states have the highest average delivery delay in days?",
        "What is the distribution of payment types by total payment value?",
    ]
    for ex in examples:
        if st.button(ex, use_container_width=True):
            st.session_state["question"] = ex

question = st.text_input(
    "Ask a question or follow-up about the Olist dataset:",
    value=st.session_state.get("question", ""),
    placeholder="e.g., Which category has the highest revenue? Then follow up: Show its monthly revenue in 2018.",
)

if st.button("Run Analysis", type="primary") and question.strip():
    with st.spinner("Generating SQL and querying DuckDB..."):
        try:
            data = run_query(question, st.session_state["thread_id"])
        except Exception as e:
            err_msg = str(e)
            if "429" in err_msg or "rate_limit" in err_msg.lower():
                st.warning("Groq rate limit reached. Please wait a few seconds and try again.")
            else:
                st.error(f"Execution error: {err_msg}")
            st.stop()

    st.session_state["chat_history"].append(data)

if st.session_state["chat_history"]:
    latest = st.session_state["chat_history"][-1]

    st.subheader("Answer")
    st.markdown(latest["final_answer"])

    with st.expander(f"Generated SQL (Attempts: {latest['attempts']})"):
        st.code(latest["sql_query"], language="sql")

    records = latest.get("records", [])
    if latest["ok"] and records:
        df = pd.DataFrame(records)
        is_truncated = bool(latest.get("truncated", False))
        if is_truncated:
            st.subheader(
                f"Query Results (showing first {len(df)} of {latest['row_count']} rows)"
            )
            dl_label = f"Download Preview CSV ({len(df)} rows)"
        else:
            st.subheader(f"Query Results ({latest['row_count']} rows)")
            dl_label = "Download CSV"
        st.dataframe(df, use_container_width=True)
        st.download_button(
            label=dl_label,
            data=df.to_csv(index=False).encode("utf-8"),
            file_name="olist_query_results.csv",
            mime="text/csv",
        )

        num_cols = df.select_dtypes(include="number").columns.tolist()
        non_num_cols = [c for c in df.columns if c not in num_cols]

        if len(df) > 1 and num_cols and non_num_cols:
            x_col = non_num_cols[0]
            y_col = num_cols[0]
            st.subheader("Auto Visualization")
            if any(k in x_col.lower() for k in ("date", "month", "year", "time")):
                fig = px.line(df, x=x_col, y=y_col, markers=True, title=f"{y_col} over {x_col}")
            else:
                fig = px.bar(df, x=x_col, y=y_col, title=f"{y_col} by {x_col}")
            st.plotly_chart(fig, use_container_width=True)
    elif not latest["ok"]:
        st.error(f"Query failed: {latest.get('error')}")

    if len(st.session_state["chat_history"]) > 1:
        with st.expander(f"Previous Turns ({len(st.session_state['chat_history']) - 1})"):
            for i, turn in enumerate(st.session_state["chat_history"][:-1], start=1):
                st.markdown(f"**Turn {i}:** {turn['question']}")
                st.markdown(turn["final_answer"])
                st.code(turn["sql_query"], language="sql")
                st.divider()
