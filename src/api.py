import logging
import uuid
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from src.agent import ask

logger = logging.getLogger(__name__)

app = FastAPI(title="SQL Analyst Agent API", version="0.2.0")


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=3, description="Natural language question about the Olist dataset")
    max_attempts: int = Field(default=3, ge=1, le=5)
    thread_id: str | None = Field(default=None, description="Conversation thread ID for multi-turn follow-ups")


class QueryResponse(BaseModel):
    thread_id: str
    question: str
    sql_query: str
    attempts: int
    ok: bool
    row_count: int = 0
    columns: list[str] = []
    data_markdown: str = ""
    records: list[dict] = []
    final_answer: str
    error: str | None = None


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=QueryResponse)
def ask_agent(req: QueryRequest):
    resolved_thread_id = req.thread_id or uuid.uuid4().hex
    try:
        out = ask(
            req.question,
            max_attempts=req.max_attempts,
            thread_id=resolved_thread_id,
        )
        res = out.get("sql_result", {})
        return QueryResponse(
            thread_id=resolved_thread_id,
            question=out["question"],
            sql_query=out["sql_query"],
            attempts=out["attempts"],
            ok=res.get("ok", False),
            row_count=res.get("row_count", 0),
            columns=res.get("columns", []),
            data_markdown=res.get("data", ""),
            records=res.get("records", []),
            final_answer=out["final_answer"],
            error=res.get("error"),
        )
    except Exception:
        logger.exception("Unhandled error in /ask endpoint")
        raise HTTPException(
            status_code=500,
            detail="Internal server error while processing query.",
        )
