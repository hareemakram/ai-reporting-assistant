"""Read-only access to the KPI warehouse plus schema introspection for the agent."""

from __future__ import annotations

import sqlite3
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.sql_guard import UnsafeSQLError, validate_sql

# Human descriptions the agent sees alongside the physical schema. Good column docs
# matter more for text-to-SQL accuracy than almost anything else.
TABLE_DOCS: dict[str, dict[str, Any]] = {
    "monthly_kpis": {
        "description": "Pre-aggregated KPIs, one row per month per region. Fastest source for company-level "
                       "trends. To get company totals SUM the additive columns across regions; recompute "
                       "ratios (churn_rate = SUM(churned_customers) / SUM(active at start), avg_order_value = "
                       "SUM(revenue)/SUM(orders)) instead of averaging them.",
        "columns": {
            "month": "Month as 'YYYY-MM' text.",
            "region": "Region name.",
            "revenue": "Net revenue (USD) from completed orders, after discounts.",
            "orders": "Number of completed orders.",
            "avg_order_value": "revenue / orders.",
            "new_customers": "Customers who signed up during the month.",
            "churned_customers": "Customers whose churn_date falls in the month.",
            "active_customers": "Active customers at month end.",
            "churn_rate": "churned_customers / customers active at the start of the month (0-1 fraction).",
            "marketing_spend": "Total marketing spend (USD) in the month.",
            "cac": "Customer acquisition cost = marketing_spend / new_customers.",
            "revenue_target": "Planned revenue target (USD).",
        },
    },
    "sales": {
        "description": "VIEW: one row per order line item, fully joined (order, customer, region, product). "
                       "Use for product, category, segment or customer level questions. Filter "
                       "status = 'completed' for revenue.",
        "columns": {
            "order_date": "ISO date 'YYYY-MM-DD'.",
            "month": "'YYYY-MM' derived from order_date.",
            "status": "'completed', 'refunded' or 'cancelled'.",
            "segment": "'Enterprise', 'Mid-Market' or 'SMB'.",
            "revenue": "Line revenue = quantity * unit_price * (1 - discount_pct/100).",
        },
    },
    "orders": {"description": "Order headers.", "columns": {"status": "'completed', 'refunded' or 'cancelled'."}},
    "order_items": {"description": "Order line items.", "columns": {"discount_pct": "Discount percent 0-100."}},
    "customers": {
        "description": "Customer accounts.",
        "columns": {"churn_date": "NULL while the customer is active.", "signup_date": "ISO date."},
    },
    "products": {"description": "Product catalog.", "columns": {"category": "Software, Hardware, Services or Subscriptions."}},
    "regions": {"description": "Sales regions.", "columns": {}},
    "marketing_spend": {"description": "Marketing spend by month, region and channel.", "columns": {}},
    "revenue_targets": {"description": "Revenue targets by month and region.", "columns": {}},
}

_ALLOWED_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
if hasattr(sqlite3, "SQLITE_RECURSIVE"):
    _ALLOWED_ACTIONS.add(sqlite3.SQLITE_RECURSIVE)


def _authorizer(action: int, *_args: Any) -> int:
    return sqlite3.SQLITE_OK if action in _ALLOWED_ACTIONS else sqlite3.SQLITE_DENY


class QueryError(Exception):
    """Raised for SQL that is unsafe, invalid, or too slow; message is safe to show the model."""


@dataclass
class QueryResult:
    result_id: str
    sql: str
    columns: list[str]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    elapsed_ms: float
    title: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, max_rows: int | None = None) -> dict[str, Any]:
        rows = self.rows if max_rows is None else self.rows[:max_rows]
        return {
            "result_id": self.result_id,
            "sql": self.sql,
            "columns": self.columns,
            "rows": rows,
            "row_count": self.row_count,
            "truncated": self.truncated,
            "elapsed_ms": round(self.elapsed_ms, 1),
            "title": self.title,
        }


class ResultStore:
    """Small LRU so the UI can export any recent result as CSV."""

    def __init__(self, capacity: int = 200) -> None:
        self.capacity = capacity
        self._items: OrderedDict[str, QueryResult] = OrderedDict()

    def put(self, result: QueryResult) -> None:
        self._items[result.result_id] = result
        self._items.move_to_end(result.result_id)
        while len(self._items) > self.capacity:
            self._items.popitem(last=False)

    def get(self, result_id: str) -> QueryResult | None:
        return self._items.get(result_id)


class Warehouse:
    def __init__(self, db_path: Path, timeout_seconds: float = 5.0, max_rows: int = 5000) -> None:
        self.db_path = Path(db_path)
        self.timeout_seconds = timeout_seconds
        self.max_rows = max_rows
        self.results = ResultStore()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, check_same_thread=False)
        conn.set_authorizer(_authorizer)
        return conn

    def query(self, sql: str, title: str = "") -> QueryResult:
        try:
            clean = validate_sql(sql)
        except UnsafeSQLError as exc:
            raise QueryError(str(exc)) from exc

        conn = self._connect()
        deadline = time.monotonic() + self.timeout_seconds
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
        start = time.perf_counter()
        try:
            cur = conn.execute(clean)
            columns = [d[0] for d in cur.description or []]
            rows = cur.fetchmany(self.max_rows + 1)
        except sqlite3.OperationalError as exc:
            msg = str(exc)
            if "interrupted" in msg:
                msg = f"Query exceeded the {self.timeout_seconds:g}s time limit. Aggregate more or add filters."
            elif "not authorized" in msg:
                msg = "Query attempted a non read-only operation and was blocked."
            raise QueryError(msg) from exc
        except sqlite3.Error as exc:
            raise QueryError(str(exc)) from exc
        finally:
            elapsed = (time.perf_counter() - start) * 1000
            conn.close()

        truncated = len(rows) > self.max_rows
        rows = [list(r) for r in rows[: self.max_rows]]
        result = QueryResult(
            result_id=uuid.uuid4().hex[:12],
            sql=clean,
            columns=columns,
            rows=rows,
            row_count=len(rows),
            truncated=truncated,
            elapsed_ms=elapsed,
            title=title,
        )
        self.results.put(result)
        return result

    # ----------------------------------------------------------------- schema
    def list_tables(self) -> list[dict[str, Any]]:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            out = []
            for name, kind in conn.execute(
                "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
            ):
                count = conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                out.append({"name": name, "type": kind, "rows": count,
                            "description": TABLE_DOCS.get(name, {}).get("description", "")})
            return out
        finally:
            conn.close()

    def describe_table(self, table: str, sample_rows: int = 3) -> dict[str, Any]:
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        try:
            known = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
            if table not in known:
                raise QueryError(f"Unknown table '{table}'. Available: {', '.join(sorted(known))}.")
            docs = TABLE_DOCS.get(table, {})
            cols = [
                {"name": r[1], "type": r[2] or "", "description": docs.get("columns", {}).get(r[1], "")}
                for r in conn.execute(f'PRAGMA table_info("{table}")')
            ]
            cur = conn.execute(f'SELECT * FROM "{table}" LIMIT {int(sample_rows)}')
            sample = [dict(zip([d[0] for d in cur.description], row)) for row in cur.fetchall()]
            info: dict[str, Any] = {"table": table, "description": docs.get("description", ""), "columns": cols,
                                    "sample_rows": sample}
            # Helpful value ranges so the model doesn't guess filters.
            names = {c["name"] for c in cols}
            if "month" in names:
                lo, hi = conn.execute(f'SELECT MIN(month), MAX(month) FROM "{table}"').fetchone()
                info["month_range"] = [lo, hi]
            for col in ("region", "segment", "category", "status", "channel"):
                if col in names:
                    info[f"distinct_{col}"] = [r[0] for r in conn.execute(
                        f'SELECT DISTINCT "{col}" FROM "{table}" ORDER BY 1 LIMIT 25')]
            return info
        finally:
            conn.close()

    def data_range(self) -> tuple[str, str]:
        res = self.query("SELECT MIN(month), MAX(month) FROM monthly_kpis")
        return res.rows[0][0], res.rows[0][1]
