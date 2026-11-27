"""Tool definitions exposed to the model, and the executor that runs them safely."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from app.charts import build_chart
from app.db import QueryError, QueryResult, Warehouse

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_tables",
        "description": "List every table and view in the KPI warehouse with row counts and a short description. "
                       "Call this first if you are unsure where data lives.",
        "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        "strict": True,
    },
    {
        "name": "describe_table",
        "description": "Get the columns (with types and business definitions), sample rows, month range and the "
                       "distinct values of key categorical columns for one table or view. Use it before filtering "
                       "on a column whose values you have not seen.",
        "input_schema": {
            "type": "object",
            "properties": {"table": {"type": "string", "description": "Exact table or view name."}},
            "required": ["table"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "run_sql",
        "description": "Execute ONE read-only SQLite SELECT (or WITH ... SELECT) query against the warehouse and "
                       "return the columns, the first rows and a result_id. Write/DDL statements, PRAGMA and "
                       "multiple statements are rejected. If the query fails you get the database error back: "
                       "fix the query and try again. Prefer aggregated queries over raw rows.",
        "input_schema": {
            "type": "object",
            "properties": {
                "sql": {"type": "string", "description": "A single SQLite SELECT statement."},
                "purpose": {"type": "string", "description": "One short sentence on what this query computes, "
                                                             "shown to the user as a step label."},
            },
            "required": ["sql", "purpose"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "present_results",
        "description": "Choose which query result to show the user as the main table and how to chart it, plus "
                       "2-3 natural follow-up questions. Call this exactly once, after your final run_sql and "
                       "before writing the answer.",
        "input_schema": {
            "type": "object",
            "properties": {
                "result_id": {"type": "string", "description": "result_id returned by run_sql."},
                "chart_type": {"type": "string",
                               "enum": ["line", "area", "bar", "hbar", "stacked_bar", "doughnut", "none"],
                               "description": "line/area for trends over time, bar/hbar to compare categories "
                                              "(hbar for more than 7), stacked_bar for category x category, "
                                              "doughnut for share of total with at most 6 slices, none for a "
                                              "single number."},
                "x": {"type": "string", "description": "Column for the x axis / labels."},
                "y": {"type": "array", "items": {"type": "string"}, "description": "Numeric column(s) to plot."},
                "group": {"type": ["string", "null"],
                          "description": "Optional column to split into one series per value (long format)."},
                "title": {"type": "string", "description": "Short chart title."},
                "follow_up_questions": {"type": "array", "items": {"type": "string"},
                                        "description": "2-3 short follow-up questions the user might ask next."},
            },
            "required": ["result_id", "chart_type", "x", "y", "group", "title", "follow_up_questions"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]


def _jsonable(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 4)
    return value


@dataclass
class ToolOutcome:
    content: str
    is_error: bool = False
    result: QueryResult | None = None
    presentation: dict[str, Any] | None = None
    event: dict[str, Any] = field(default_factory=dict)


class ToolExecutor:
    """Runs tool calls against the warehouse and keeps the results produced during a turn."""

    def __init__(self, warehouse: Warehouse, rows_shown_to_model: int = 60) -> None:
        self.warehouse = warehouse
        self.rows_shown_to_model = rows_shown_to_model
        self.results: dict[str, QueryResult] = {}
        self.presentation: dict[str, Any] | None = None

    def execute(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        try:
            if name == "list_tables":
                tables = self.warehouse.list_tables()
                return ToolOutcome(json.dumps(tables), event={"summary": f"{len(tables)} tables and views"})
            if name == "describe_table":
                info = self.warehouse.describe_table(str(args.get("table", "")))
                return ToolOutcome(json.dumps(info, default=str),
                                   event={"summary": f"{len(info['columns'])} columns in {info['table']}"})
            if name == "run_sql":
                return self._run_sql(str(args.get("sql", "")), str(args.get("purpose", "")))
            if name == "present_results":
                return self._present(args)
            return ToolOutcome(f"Unknown tool '{name}'.", is_error=True, event={"summary": "unknown tool"})
        except QueryError as exc:
            return ToolOutcome(f"Error: {exc}", is_error=True, event={"summary": str(exc), "error": str(exc)})

    def _run_sql(self, sql: str, purpose: str) -> ToolOutcome:
        try:
            result = self.warehouse.query(sql, title=purpose)
        except QueryError as exc:
            return ToolOutcome(
                f"SQL error: {exc}\nFix the query and call run_sql again.",
                is_error=True,
                event={"summary": "Query failed", "error": str(exc), "sql": sql},
            )
        self.results[result.result_id] = result
        shown = result.rows[: self.rows_shown_to_model]
        payload = {
            "result_id": result.result_id,
            "columns": result.columns,
            "rows": [[_jsonable(v) for v in r] for r in shown],
            "row_count": result.row_count,
            "rows_omitted": max(0, result.row_count - len(shown)),
            "truncated_at_limit": result.truncated,
        }
        if not result.rows:
            payload["note"] = "Query returned no rows. Check filter values (e.g. month format 'YYYY-MM', exact names)."
        return ToolOutcome(
            json.dumps(payload, default=str),
            result=result,
            event={"summary": f"{result.row_count} row(s) in {result.elapsed_ms:.0f} ms", "sql": result.sql,
                   "result": result.to_dict(max_rows=50)},
        )

    def _present(self, args: dict[str, Any]) -> ToolOutcome:
        rid = str(args.get("result_id", ""))
        result = self.results.get(rid)
        if result is None:
            return ToolOutcome(f"Unknown result_id '{rid}'. Use one returned by run_sql in this turn.",
                               is_error=True, event={"summary": "unknown result"})
        chart = build_chart(result, args, title=str(args.get("title", "")))
        self.presentation = {
            "result_id": rid,
            "chart": chart,
            "follow_ups": [str(q) for q in (args.get("follow_up_questions") or [])][:3],
            "title": args.get("title") or result.title,
        }
        return ToolOutcome("Presentation saved. Now write the final answer for the user.",
                           presentation=self.presentation, event={"summary": "Chart and table prepared"})
