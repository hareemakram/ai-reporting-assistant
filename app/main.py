"""FastAPI application: REST + streaming chat API and the web UI."""

from __future__ import annotations

import csv
import io
import json
import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agent.claude_agent import ClaudeAgent
from app.agent.mock_agent import MockAgent
from app.charts import infer_chart
from app.config import Settings, get_settings
from app.dashboard import SUGGESTIONS, build_dashboard
from app.db import QueryError, Warehouse
from app.seed import generate
from app.store import ConversationStore

log = logging.getLogger("reporting-assistant")
STATIC_DIR = Path(__file__).parent / "static"


class Services:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        if settings.auto_seed and not settings.db_path.exists():
            generate(settings.db_path)
        if not settings.db_path.exists():
            raise RuntimeError(f"KPI database not found at {settings.db_path}. Run: python -m app.seed")
        self.warehouse = Warehouse(settings.db_path, settings.sql_timeout_seconds, settings.max_result_rows)
        self.store = ConversationStore(settings.state_db_path)
        if settings.resolved_mode == "claude":
            self.agent: Any = ClaudeAgent(self.warehouse, settings)
        else:
            self.agent = MockAgent(self.warehouse, delay=float(os.getenv("MOCK_DELAY", "0.35")))


@lru_cache(maxsize=1)
def services() -> Services:
    return Services(get_settings())


app = FastAPI(title="AI Reporting Assistant", version="1.0.0",
              description="Ask questions about monthly KPIs in plain English.")


class ChatRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    conversation_id: str | None = None


class SQLRequest(BaseModel):
    sql: str = Field(..., min_length=1, max_length=20000)


class FeedbackRequest(BaseModel):
    rating: int = Field(..., ge=-1, le=1)


# --------------------------------------------------------------------------- chat
def _chat_events(req: ChatRequest) -> Iterator[dict[str, Any]]:
    svc = services()
    conv = svc.store.get(req.conversation_id) if req.conversation_id else None
    if conv is None:
        conv = svc.store.create(req.question.strip(), svc.agent.mode)
    yield {"type": "conversation", "id": conv.id, "title": conv.title}
    try:
        for event in svc.agent.run(req.question.strip(), conv):
            if event["type"] == "final":
                event["turn"] = svc.store.append_turn(conv, event["turn"])
            yield event
    except Exception as exc:  # surface unexpected failures to the UI instead of a dead stream
        log.exception("agent failure")
        yield {"type": "error", "message": f"Unexpected error: {exc}"}


@app.post("/api/chat")
def chat_stream(req: ChatRequest) -> StreamingResponse:
    """Stream agent progress as newline-delimited JSON events."""
    def gen() -> Iterator[bytes]:
        for event in _chat_events(req):
            yield (json.dumps(event, default=str) + "\n").encode()
    return StreamingResponse(gen(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/chat/sync")
def chat_sync(req: ChatRequest) -> JSONResponse:
    """Same as /api/chat but returns only the final turn (handy for scripts and tests)."""
    conv_id, final, errors = None, None, []
    for event in _chat_events(req):
        if event["type"] == "conversation":
            conv_id = event["id"]
        elif event["type"] == "final":
            final = event["turn"]
        elif event["type"] == "error":
            errors.append(event["message"])
    if final is None:
        raise HTTPException(status_code=502, detail="; ".join(errors) or "No answer produced")
    return JSONResponse({"conversation_id": conv_id, "turn": final})


# --------------------------------------------------------------------------- data
@app.get("/api/health")
def health() -> dict[str, Any]:
    svc = services()
    first, last = svc.warehouse.data_range()
    return {"status": "ok", "mode": svc.agent.mode, "model": svc.agent.model, "data_range": [first, last]}


@app.get("/api/dashboard")
def dashboard() -> dict[str, Any]:
    return build_dashboard(services().warehouse)


@app.get("/api/suggestions")
def suggestions() -> list[dict[str, str]]:
    return SUGGESTIONS


@app.get("/api/schema")
def schema() -> list[dict[str, Any]]:
    wh = services().warehouse
    return [dict(t, **wh.describe_table(t["name"], sample_rows=0)) for t in wh.list_tables()]


@app.post("/api/sql")
def run_sql(req: SQLRequest) -> dict[str, Any]:
    """Run an edited read-only query from the SQL panel (same guardrails as the agent)."""
    try:
        result = services().warehouse.query(req.sql, title="Custom query")
    except QueryError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"result": result.to_dict(max_rows=500), "chart": infer_chart(result, "Custom query")}


@app.get("/api/results/{result_id}.csv")
def export_csv(result_id: str) -> StreamingResponse:
    result = services().warehouse.results.get(result_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Result expired. Re-run the question to export it.")
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(result.columns)
    writer.writerows(result.rows)
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="kpi-result-{result_id}.csv"'})


# --------------------------------------------------------------------------- history
@app.get("/api/conversations")
def list_conversations() -> list[dict[str, Any]]:
    return services().store.list()


@app.get("/api/conversations/{conv_id}")
def get_conversation(conv_id: str) -> dict[str, Any]:
    conv = services().store.get(conv_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {**conv.summary(), "turns": conv.turns}


@app.delete("/api/conversations/{conv_id}")
def delete_conversation(conv_id: str) -> dict[str, bool]:
    if not services().store.delete(conv_id):
        raise HTTPException(status_code=404, detail="Conversation not found")
    return {"deleted": True}


@app.post("/api/turns/{turn_id}/feedback")
def feedback(turn_id: str, req: FeedbackRequest) -> dict[str, bool]:
    if not services().store.set_feedback(turn_id, req.rating):
        raise HTTPException(status_code=404, detail="Turn not found")
    return {"ok": True}


# --------------------------------------------------------------------------- UI
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
