"""Turn a query result into a chart specification the web UI can render with Chart.js."""

from __future__ import annotations

import re
from typing import Any

from app.db import QueryResult

CHART_TYPES = {"line", "area", "bar", "hbar", "stacked_bar", "doughnut", "none"}
TEMPORAL_NAMES = {"month", "order_date", "date", "day", "week", "quarter", "year", "signup_month", "period"}
_CURRENCY = re.compile(r"revenue|spend|cac|value|price|target|amount|sales|aov|cost|ltv", re.I)
_PERCENT = re.compile(r"rate|pct|percent|share|growth|margin|change|ratio|attainment", re.I)


def value_format(column: str, values: list[Any]) -> str:
    if _PERCENT.search(column):
        nums = [abs(v) for v in values if isinstance(v, (int, float))]
        # Fractions (0.034) vs already-multiplied percents (3.4).
        return "percent_fraction" if nums and max(nums) <= 1.5 else "percent"
    if _CURRENCY.search(column):
        return "currency"
    return "number"


def _is_numeric(values: list[Any]) -> bool:
    vals = [v for v in values if v is not None]
    return bool(vals) and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals)


def _is_temporal(name: str, values: list[Any]) -> bool:
    if name.lower() in TEMPORAL_NAMES:
        return True
    vals = [v for v in values if v is not None][:20]
    return bool(vals) and all(isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}(-\d{2})?|\d{4}-Q\d", v) for v in vals)


def _column_values(result: QueryResult, idx: int) -> list[Any]:
    return [r[idx] for r in result.rows]


def _series_spec(result: QueryResult, x: str, ys: list[str], group: str | None, kind: str, title: str) -> dict[str, Any]:
    cols = result.columns
    xi = cols.index(x)
    labels: list[Any] = []
    datasets: list[dict[str, Any]] = []
    if group:
        gi, yi = cols.index(group), cols.index(ys[0])
        groups: dict[Any, dict[Any, Any]] = {}
        for row in result.rows:
            if row[xi] not in labels:
                labels.append(row[xi])
            groups.setdefault(row[gi], {})[row[xi]] = row[yi]
        # Order groups by total so the legend reads largest first.
        ordered = sorted(groups.items(), key=lambda kv: -sum(v or 0 for v in kv[1].values() if isinstance(v, (int, float))))
        for name, values in ordered[:10]:
            datasets.append({"label": str(name), "data": [values.get(lbl) for lbl in labels]})
        fmt = value_format(ys[0], _column_values(result, yi))
    else:
        labels = _column_values(result, xi)
        for y in ys:
            yi = cols.index(y)
            datasets.append({"label": y, "data": _column_values(result, yi)})
        fmt = value_format(ys[0], _column_values(result, cols.index(ys[0])))
    return {"type": kind, "title": title, "x": x, "y": ys, "group": group, "labels": labels,
            "datasets": datasets, "format": fmt, "result_id": result.result_id}


def infer_chart(result: QueryResult, title: str = "") -> dict[str, Any] | None:
    if not result.rows or len(result.columns) < 2 or result.row_count < 2:
        return None
    cols = result.columns
    numeric = [c for i, c in enumerate(cols) if _is_numeric(_column_values(result, i))]
    temporal = [c for i, c in enumerate(cols) if _is_temporal(c, _column_values(result, i)) and c not in numeric]
    categorical = [c for c in cols if c not in numeric and c not in temporal]
    if not numeric:
        return None
    # Drop id-like numeric columns from the measures.
    measures = [c for c in numeric if not c.lower().endswith("_id") and c.lower() not in {"id", "year"}] or numeric

    if temporal:
        x = temporal[0]
        if categorical and len(measures) >= 1:
            return _series_spec(result, x, [measures[0]], categorical[0], "line", title)
        # Avoid plotting wildly different scales together: keep measures with the same format.
        fmt0 = value_format(measures[0], _column_values(result, cols.index(measures[0])))
        same = [m for m in measures if value_format(m, _column_values(result, cols.index(m))) == fmt0][:4]
        return _series_spec(result, x, same, None, "line", title)

    if categorical:
        x = categorical[0]
        if len(categorical) >= 2 and len(measures) >= 1:
            return _series_spec(result, x, [measures[0]], categorical[1], "stacked_bar", title)
        y = measures[0]
        kind = "hbar" if result.row_count > 7 else "bar"
        if re.search(r"share|pct_of|mix", y, re.I) and result.row_count <= 6:
            kind = "doughnut"
        return _series_spec(result, x, [y], None, kind, title)
    return None


def build_chart(result: QueryResult, request: dict[str, Any] | None = None, title: str = "") -> dict[str, Any] | None:
    """Use the agent's requested chart when it is valid, otherwise infer one."""
    if request:
        kind = str(request.get("chart_type", "")).lower()
        if kind == "none":
            return None
        x = request.get("x")
        ys = [y for y in (request.get("y") or []) if y in result.columns]
        group = request.get("group") if request.get("group") in result.columns else None
        if kind in CHART_TYPES and x in result.columns and ys and result.row_count >= 1:
            return _series_spec(result, x, ys[:1] if group else ys[:4], group, kind, request.get("title") or title)
    return infer_chart(result, title)
