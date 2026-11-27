"""Shared types for the agents: the event stream and the final turn payload."""

from __future__ import annotations

import time
from typing import Any, Iterator, Protocol

from app.charts import build_chart
from app.agent.tools import ToolExecutor

Event = dict[str, Any]


class Agent(Protocol):
    mode: str
    model: str

    def run(self, question: str, conversation: "ConversationState") -> Iterator[Event]:
        ...


class ConversationState(Protocol):
    id: str
    llm_messages: list[dict[str, Any]]
    turns: list[dict[str, Any]]


def build_final_turn(
    *,
    question: str,
    answer: str,
    executor: ToolExecutor,
    steps: list[dict[str, Any]],
    started: float,
    mode: str,
    model: str,
    default_follow_ups: list[str] | None = None,
) -> dict[str, Any]:
    """Assemble what the UI shows for one question: answer, main table, chart, SQL and steps."""
    presentation = executor.presentation or {}
    result = None
    if presentation.get("result_id"):
        result = executor.results.get(presentation["result_id"])
    if result is None and executor.results:
        result = list(executor.results.values())[-1]  # fall back to the last successful query
    chart = presentation.get("chart") if presentation else None
    if result is not None and not presentation:
        chart = build_chart(result, None, title=result.title)
    follow_ups = presentation.get("follow_ups") or default_follow_ups or []
    return {
        "question": question,
        "answer": answer.strip(),
        "result": result.to_dict(max_rows=500) if result else None,
        "chart": chart,
        "sql": result.sql if result else None,
        "follow_ups": follow_ups,
        "steps": steps,
        "mode": mode,
        "model": model,
        "elapsed_ms": round((time.perf_counter() - started) * 1000),
    }
