from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from src.agent import ask

app = FastAPI(title="SQL Analyst Agent API", version="0.1.0")


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=3, description="Natural language question about the Olist dataset")
    max_attempts: int = Field(default=3, ge=1, le=5)


class QueryResponse(BaseModel):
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
    try:
        out = ask(req.question, max_attempts=req.max_attempts)
        res = out.get("sql_result", {})
        return QueryResponse(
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
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
