import os
import pandas as pd
import plotly.express as px
import requests
import streamlit as st

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000/ask")

st.set_page_config(page_title="SQL Analyst Agent", page_icon="📊", layout="wide")
st.title("📊 Olist SQL Analyst Agent")
st.caption("Ask business questions in plain English. Powered by DuckDB + LangGraph + Groq.")

with st.sidebar:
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
    "Ask a question about the Olist dataset:",
    value=st.session_state.get("question", ""),
    placeholder="e.g., Top 5 states by total revenue...",
)

if st.button("Run Analysis", type="primary") and question.strip():
    with st.spinner("Generating SQL and querying DuckDB..."):
        try:
            resp = requests.post(API_URL, json={"question": question}, timeout=60)
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            st.error(f"API error: {e}")
            st.stop()

    st.subheader("Answer")
    st.markdown(data["final_answer"])

    with st.expander(f"Generated SQL (Attempts: {data['attempts']})"):
        st.code(data["sql_query"], language="sql")

    records = data.get("records", [])
    if data["ok"] and records:
        df = pd.DataFrame(records)
        st.subheader(f"Query Results ({data['row_count']} total rows)")
        st.dataframe(df, use_container_width=True)

        # Auto-chart when there's at least 1 categorical/time column and 1 numeric column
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
    elif not data["ok"]:
        st.error(f"Query failed: {data.get('error')}")
