"""Offline reporting engine: a deterministic question parser that writes real SQL.

It lets the whole app (dashboard, chat, charts, SQL view, CSV export) run with no API key.
Questions are parsed into an intent (metric, breakdown, period, comparison), turned into
SQL, executed through the same read-only tool executor the Claude agent uses, and the
answer is written from the actual query results. It understands the common KPI question
shapes; anything else gets a clear "here is what I can answer" reply.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Iterator

from app.agent.base import ConversationState, Event, build_final_turn
from app.agent.tools import ToolExecutor
from app.db import Warehouse

MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
MONTH_FULL = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
              "november", "december"]


# --------------------------------------------------------------------------- metrics
@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    fmt: str  # money | number | pct
    kpi_expr: str | None  # expression over monthly_kpis
    sales_expr: str | None = None  # expression over the sales view (status = 'completed')
    stock: bool = False  # point-in-time measure (don't sum across months)
    higher_is_better: bool = True


METRICS: dict[str, Metric] = {
    "revenue": Metric("revenue", "Revenue", "money", "ROUND(SUM(revenue), 2)", "ROUND(SUM(revenue), 2)"),
    "orders": Metric("orders", "Orders", "number", "SUM(orders)", "COUNT(DISTINCT order_id)"),
    "avg_order_value": Metric("avg_order_value", "Average order value", "money",
                              "ROUND(SUM(revenue) * 1.0 / NULLIF(SUM(orders), 0), 2)",
                              "ROUND(SUM(revenue) * 1.0 / NULLIF(COUNT(DISTINCT order_id), 0), 2)"),
    "units": Metric("units", "Units sold", "number", None, "SUM(quantity)"),
    "new_customers": Metric("new_customers", "New customers", "number", "SUM(new_customers)"),
    "churned_customers": Metric("churned_customers", "Churned customers", "number", "SUM(churned_customers)",
                                higher_is_better=False),
    "active_customers": Metric("active_customers", "Active customers", "number", "SUM(active_customers)",
                               stock=True),
    "churn_rate": Metric("churn_rate", "Churn rate", "pct",
                         "ROUND(SUM(churned_customers) * 1.0 / "
                         "NULLIF(SUM(active_customers - new_customers + churned_customers), 0), 4)",
                         higher_is_better=False),
    "marketing_spend": Metric("marketing_spend", "Marketing spend", "money", "ROUND(SUM(marketing_spend), 2)"),
    "cac": Metric("cac", "Customer acquisition cost", "money",
                  "ROUND(SUM(marketing_spend) * 1.0 / NULLIF(SUM(new_customers), 0), 2)", higher_is_better=False),
}

METRIC_PATTERNS: list[tuple[str, str]] = [
    (r"\bchurn(ed)?\s+customers\b|\bhow many (customers )?(have )?churn", "churned_customers"),
    (r"\bchurn|\bretention|\battrition", "churn_rate"),
    (r"\bcac\b|acquisition cost|cost per (new )?customer|cost to acquire", "cac"),
    (r"average order value|\baov\b|basket size|avg\.? order|order size", "avg_order_value"),
    (r"new customers?|sign ?ups?|signups|acquired|acquisitions?|new logos?", "new_customers"),
    (r"marketing|ad spend|\bspend\b|spending|budget", "marketing_spend"),
    (r"units?|quantity|volume sold", "units"),
    (r"\borders?\b|purchases|transactions", "orders"),
    (r"active customers|customer base|customer count|how many customers|number of customers|\bcustomers\b",
     "active_customers"),
    (r"revenue|sales|income|turnover|money|earn|\bmade\b|top ?line|selling|perform", "revenue"),
]

REGION_ALIASES = {
    "north america": "North America", "usa": "North America", "us ": "North America", "na ": "North America",
    "europe": "Europe", "emea": "Europe", "eu ": "Europe",
    "asia pacific": "Asia Pacific", "apac": "Asia Pacific", "asia": "Asia Pacific",
    "latin america": "Latin America", "latam": "Latin America", "south america": "Latin America",
    "middle east": "Middle East & Africa", "africa": "Middle East & Africa", "mea": "Middle East & Africa",
}
SEGMENT_ALIASES = {"enterprise": "Enterprise", "mid-market": "Mid-Market", "mid market": "Mid-Market",
                   "midmarket": "Mid-Market", "smb": "SMB", "small business": "SMB"}


# --------------------------------------------------------------------------- helpers
def add_months(month: str, n: int) -> str:
    y, m = int(month[:4]), int(month[5:7])
    idx = y * 12 + (m - 1) + n
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


def months_between(a: str, b: str) -> int:
    return (int(b[:4]) * 12 + int(b[5:7])) - (int(a[:4]) * 12 + int(a[5:7])) + 1


def month_label(month: str) -> str:
    return f"{MONTHS[int(month[5:7]) - 1].title()} {month[:4]}"


def period_label(start: str, end: str) -> str:
    if start == end:
        return month_label(start)
    if start[:4] == end[:4]:
        return f"{MONTHS[int(start[5:7]) - 1].title()}-{MONTHS[int(end[5:7]) - 1].title()} {end[:4]}"
    return f"{month_label(start)} - {month_label(end)}"


def fmt_money(v: float | None) -> str:
    if v is None:
        return "n/a"
    a = abs(v)
    sign = "-" if v < 0 else ""
    if a >= 1e9:
        return f"{sign}${a / 1e9:.2f}B"
    if a >= 1e6:
        return f"{sign}${a / 1e6:.2f}M"
    if a >= 1e4:
        return f"{sign}${a / 1e3:.1f}K"
    return f"{sign}${a:,.2f}"


def fmt_value(v: Any, fmt: str) -> str:
    if v is None:
        return "n/a"
    if fmt == "money":
        return fmt_money(float(v))
    if fmt == "pct":
        return f"{float(v) * 100:.1f}%"
    return f"{float(v):,.0f}" if float(v).is_integer() or abs(v) >= 100 else f"{float(v):,.2f}"


def fmt_change(cur: float | None, prev: float | None, fmt: str) -> str:
    """'up 12.3%' style text; churn-like rates report the change in percentage points."""
    if cur is None or prev is None:
        return "with no comparable prior figure"
    if fmt == "pct":
        diff = (cur - prev) * 100
        word = "up" if diff > 0 else "down" if diff < 0 else "flat"
        return f"{word} {abs(diff):.1f} pts" if word != "flat" else "flat"
    if not prev:
        return "with no comparable prior figure"
    pct = (cur - prev) / abs(prev) * 100
    if abs(pct) < 0.05:
        return "flat"
    return f"{'up' if pct > 0 else 'down'} {abs(pct):.1f}%"


def sql_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


# --------------------------------------------------------------------------- intent
@dataclass
class Intent:
    kind: str = "metric"  # metric | summary | target | help
    metric: Metric = field(default_factory=lambda: METRICS["revenue"])
    metric_explicit: bool = False
    dimension: str | None = None  # region | product | category | segment | customer_name | channel
    trend: bool = False
    compare: str | None = None  # mom | yoy | None
    start: str = ""
    end: str = ""
    period_explicit: bool = False
    filters: dict[str, str] = field(default_factory=dict)
    order_desc: bool = True
    limit: int | None = None
    data_first: str = ""
    assumptions: list[str] = field(default_factory=list)


class QuestionParser:
    def __init__(self, first_month: str, last_month: str, products: list[str], categories: list[str]) -> None:
        self.first = first_month
        self.last = last_month
        self.products = products
        self.categories = categories

    def _clip(self, start: str, end: str) -> tuple[str, str]:
        return max(start, self.first), min(end, self.last)

    def _latest_occurrence(self, month_num: int) -> str:
        candidate = f"{self.last[:4]}-{month_num:02d}"
        return candidate if candidate <= self.last else f"{int(self.last[:4]) - 1}-{month_num:02d}"

    def parse_period(self, q: str, it: Intent) -> None:
        last = self.last
        m = re.search(r"\b(?:last|past|previous|trailing)\s+(\d{1,2}|twelve|six|three|two|eighteen|twenty[- ]four)"
                      r"\s+months?\b", q)
        words = {"twelve": 12, "six": 6, "three": 3, "two": 2, "eighteen": 18, "twenty-four": 24, "twenty four": 24}
        if m:
            n = int(m.group(1)) if m.group(1).isdigit() else words[m.group(1)]
            it.start, it.end = self._clip(add_months(last, -(n - 1)), last)
            it.period_explicit = True
            if n > 1 and not it.dimension and not it.compare:
                it.trend = True
            return
        if re.search(r"\b(last|past|previous|trailing)\s+(12 months|year)\b|\bpast year\b|\blast twelve", q) and \
                not re.search(r"\blast year\b", q):
            it.start, it.end = self._clip(add_months(last, -11), last)
            it.period_explicit = True
            return
        qm = re.search(r"\bq([1-4])\s*(?:of\s*)?(20\d\d)?\b", q)
        if qm:
            qn = int(qm.group(1))
            year = qm.group(2) or (last[:4] if f"{last[:4]}-{qn * 3:02d}" <= last else str(int(last[:4]) - 1))
            it.start, it.end = self._clip(f"{year}-{qn * 3 - 2:02d}", f"{year}-{qn * 3:02d}")
            it.period_explicit = True
            return
        if re.search(r"\b(last|previous|past|this|latest|recent) quarter\b", q):
            it.start, it.end = add_months(last, -2), last
            it.period_explicit = True
            return
        if re.search(r"\b(ytd|year to date|year-to-date|this year)\b", q):
            it.start, it.end = self._clip(f"{last[:4]}-01", last)
            it.period_explicit = True
            return
        if re.search(r"\b(last|previous) year\b", q):
            y = int(last[:4]) - 1
            it.start, it.end = self._clip(f"{y}-01", f"{y}-12")
            it.period_explicit = True
            return
        iso = re.search(r"\b(20\d\d)-(0[1-9]|1[0-2])\b", q)
        if iso:
            it.start = it.end = f"{iso.group(1)}-{iso.group(2)}"
            it.period_explicit = True
            return
        names = "|".join(MONTH_FULL + [m for m in MONTHS if m != "may"] + ["sept"])
        mm = re.search(rf"\b({names})\b\.?\s*(20\d\d)?", q)
        if mm:
            token = mm.group(1)[:3]
            num = MONTHS.index(token) + 1
            month = f"{mm.group(2)}-{num:02d}" if mm.group(2) else self._latest_occurrence(num)
            it.start = it.end = month
            it.period_explicit = True
            return
        yr = re.search(r"\b(?:in|for|during|of)?\s*(20\d\d)\b", q)
        if yr:
            it.start, it.end = self._clip(f"{yr.group(1)}-01", f"{yr.group(1)}-12")
            it.period_explicit = True
            return
        if re.search(r"\b(this|current|latest|last|previous|past|prior) month\b", q):
            it.start = it.end = last
            it.period_explicit = True
            return
        if re.search(r"\ball[- ]time\b|\boverall\b|\btotal\b.*\bever\b|\bsince (the )?(start|beginning|launch)", q):
            it.start, it.end = self.first, self.last
            it.period_explicit = True
            return
        # Defaults
        if it.trend:
            it.start, it.end = self._clip(add_months(last, -11), last)
            it.assumptions.append(f"showing the last 12 months ({period_label(it.start, it.end)})")
        elif it.dimension:
            if it.metric.stock:
                it.start = it.end = last
            else:
                it.start, it.end = self._clip(add_months(last, -2), last)
                it.assumptions.append(f"using the latest quarter ({period_label(it.start, it.end)})")
        else:
            it.start = it.end = last
            if not re.search(r"\b(this|current|latest|last) month\b", q):
                it.assumptions.append(f"using the latest month in the data ({month_label(last)})")

    def parse(self, question: str) -> Intent:
        q = " " + question.lower().replace("’", "'").replace("?", " ").replace(",", " ") + " "
        it = Intent(data_first=self.first)

        if re.search(r"\b(help|what can you|what questions|examples?)\b", q) and len(q) < 60:
            it.kind = "help"
            return it
        if re.search(r"\b(summary|summari[sz]e|overview|how (are|did) we (do|doing)|how's business|"
                     r"how is business|executive|snapshot|scorecard|headline|kpis?\b|key metrics|highlights)", q) \
                and not re.search(r"\bby (region|product|segment|category)\b", q):
            it.kind = "summary"
        if re.search(r"\btargets?\b|\bplan\b|\bquota|attainment|on track|forecast vs|vs\.? goal|\bgoals?\b", q):
            it.kind = "target"

        for pattern, key in METRIC_PATTERNS:
            if re.search(pattern, q):
                it.metric = METRICS[key]
                it.metric_explicit = True
                break

        # Filters
        for alias, region in REGION_ALIASES.items():
            if alias in q:
                it.filters["region"] = region
                break
        for alias, seg in SEGMENT_ALIASES.items():
            if re.search(rf"\b{re.escape(alias)}\b", q):
                it.filters["segment"] = seg
                break
        for product in sorted(self.products, key=len, reverse=True):
            if product.lower() in q:
                it.filters["product"] = product
                break
        for cat in self.categories:
            if re.search(rf"\b{cat.lower().rstrip('s')}s?\b", q) and "product" not in it.filters:
                it.filters["category"] = cat
                break

        # Dimension
        if re.search(r"\b(regions?|regional|geograph\w*|countr\w*|markets?|territor\w*)\b", q) and "region" not in it.filters:
            it.dimension = "region"
        elif re.search(r"\b(categor(y|ies)|product lines?|lines? of business)\b", q):
            it.dimension = "category"
            it.filters.pop("category", None)
        elif re.search(r"\b(by|per|each|which|top|best|worst|across|breakdown)\b[\w\s-]{0,20}\bproducts?\b|"
                       r"\bproducts?\b[\w\s-]{0,12}\b(sold|perform|selling)|best[- ]selling|top[- ]selling", q):
            it.dimension = "product"
            it.filters.pop("category", None) if re.search(r"\bby product", q) else None
        elif re.search(r"\bsegments?\b|\bby (company )?size\b|enterprise vs|smb vs", q):
            it.dimension = "segment"
            it.filters.pop("segment", None)
        elif re.search(r"\bchannels?\b", q):
            it.dimension = "channel"
            it.metric = METRICS["marketing_spend"] if it.metric.key not in {"marketing_spend"} else it.metric
        elif re.search(r"\b(top|biggest|largest|best|most valuable|highest[- ]spending)\b[\w\s-]{0,15}\b(customers?|accounts?|clients?)\b", q):
            it.dimension = "customer_name"
            it.metric = METRICS["revenue"] if it.metric.key == "active_customers" else it.metric
        elif "product" in it.filters and re.search(r"\b(products?)\b", q) and "which" in q:
            it.dimension = "product"

        if re.search(r"\b(lowest|worst|least|bottom|smallest|weakest)\b", q):
            it.order_desc = False
        top = re.search(r"\b(?:top|bottom|best|worst)\s+(\d{1,2})\b", q)
        if top:
            it.limit = int(top.group(1))

        # Comparison / trend
        if re.search(r"year[- ]over[- ]year|\byoy\b|same month last year|vs\.? last year|compared to last year", q):
            it.compare = "yoy"
        elif re.search(r"month[- ]over[- ]month|\bmom\b|\bvs\.?\b|versus|compare|compared|change|growth|grow|grew|"
                       r"increase|decrease|declin|drop|jump|improv|previous month|prior month|up or down", q):
            it.compare = "mom"
        if re.search(r"\btrends?\b|over time|monthly|by month|each month|per month|month by month|history|"
                     r"historical|trajectory|over the (last|past)|time series|evolv|seasonal|spike", q):
            it.trend = True
            if it.compare == "mom" and not re.search(r"month[- ]over[- ]month|\bmom\b", q):
                it.compare = None
        if it.trend and it.compare == "mom" and it.dimension is None:
            it.compare = None  # a monthly series already shows month-over-month movement

        if it.metric.kpi_expr is None and it.dimension in {None, "region"} and not it.filters.keys() - {"region"}:
            if it.dimension is None and not it.filters:
                it.dimension = "product"
        if it.dimension == "channel" and it.metric.key != "marketing_spend":
            it.metric = METRICS["marketing_spend"]
        self.parse_period(re.sub(r"\b(vs\.?|versus|compared (to|with)|than|from|over) last year\b", " ", q), it)

        if it.compare and it.trend:
            it.compare = None
        if it.kind == "metric" and not it.metric_explicit and not it.dimension and not it.filters:
            it.kind = "summary" if re.search(r"\b(doing|perform|business|month|quarter|status)\b", q) else "unknown"
        return it


# --------------------------------------------------------------------------- SQL builders
def _where(it: Intent, start: str, end: str, source: str) -> str:
    clauses = [f"month BETWEEN {sql_str(start)} AND {sql_str(end)}"]
    if source == "sales":
        clauses.insert(0, "status = 'completed'")
    for col, val in it.filters.items():
        if source == "kpi" and col != "region":
            continue
        clauses.append(f"{col} = {sql_str(val)}")
    return " AND ".join(clauses)


def uses_sales(it: Intent) -> bool:
    return (it.dimension in {"product", "category", "customer_name"}
            or bool(set(it.filters) & {"product", "category"})
            or (it.dimension == "segment" or "segment" in it.filters) and it.metric.sales_expr is not None
            or it.metric.kpi_expr is None)


def metric_source(it: Intent) -> tuple[str, str, str]:
    """Return (from_table, expression, source_tag)."""
    if it.dimension == "channel":
        return ("(SELECT ms.month, r.name AS region, ms.channel, ms.spend FROM marketing_spend ms "
                "JOIN regions r USING (region_id))", "ROUND(SUM(spend), 2)", "kpi")
    if uses_sales(it):
        if it.metric.sales_expr is None:
            it.assumptions.append(f"{it.metric.label.lower()} isn't tracked at this level, so showing revenue")
            it.metric = METRICS["revenue"]
        return "sales", it.metric.sales_expr or "", "sales"
    return "monthly_kpis", it.metric.kpi_expr or "", "kpi"


def build_segment_churn_sql(it: Intent) -> str:
    start, end = it.start, it.end
    col = it.metric.key
    churned = (f"SUM(CASE WHEN churn_date BETWEEN {sql_str(start + '-01')} AND {sql_str(end + '-31')} "
               f"THEN 1 ELSE 0 END)")
    base = (f"SUM(CASE WHEN signup_date < {sql_str(start + '-01')} AND (churn_date IS NULL OR churn_date >= "
            f"{sql_str(start + '-01')}) THEN 1 ELSE 0 END)")
    extra = ""
    if "region" in it.filters:
        extra = f" WHERE r.name = {sql_str(it.filters['region'])}"
    expr = {"churned_customers": churned,
            "churn_rate": f"ROUND({churned} * 1.0 / NULLIF({base}, 0) / {months_between(start, end)}, 4)",
            "new_customers": f"SUM(CASE WHEN signup_date BETWEEN {sql_str(start + '-01')} AND "
                             f"{sql_str(end + '-31')} THEN 1 ELSE 0 END)",
            "active_customers": f"SUM(CASE WHEN signup_date <= {sql_str(end + '-31')} AND (churn_date IS NULL OR "
                                f"churn_date > {sql_str(end + '-31')}) THEN 1 ELSE 0 END)"}[col]
    return (f"SELECT c.segment, {expr} AS {col}\nFROM customers c JOIN regions r USING (region_id){extra}\n"
            f"GROUP BY c.segment\nORDER BY {col} {'DESC' if it.order_desc else 'ASC'}")


def _prev_available(it: Intent, ps: str) -> bool:
    return not it.data_first or ps >= it.data_first


def build_metric_sql(it: Intent) -> tuple[str, dict[str, Any]]:
    """Return SQL and a chart request for a metric intent."""
    m = it.metric
    if it.dimension == "segment" and m.key in {"churn_rate", "churned_customers", "new_customers",
                                                "active_customers"}:
        return build_segment_churn_sql(it), {"chart_type": "bar", "x": "segment", "y": [m.key]}

    table, expr, source = metric_source(it)
    m = it.metric
    dim = it.dimension
    order = "DESC" if it.order_desc else "ASC"

    if it.trend:
        group = f"month, {dim}" if dim else "month"
        sql = (f"SELECT {group}, {expr} AS {m.key}\nFROM {table}\nWHERE {_where(it, it.start, it.end, source)}\n"
               f"GROUP BY {group}\nORDER BY month" + (f", {m.key} DESC" if dim else ""))
        return sql, {"chart_type": "line", "x": "month", "y": [m.key], "group": dim}

    if it.compare:
        n = months_between(it.start, it.end)
        if it.compare == "yoy":
            ps, pe = add_months(it.start, -12), add_months(it.end, -12)
        else:
            ps, pe = add_months(it.start, -n), add_months(it.end, -n)
        cur_s, cur_e = it.start, it.end
        stock_cur = f" AND month = {sql_str(cur_e)}" if m.stock and source == "kpi" else ""
        stock_prev = f" AND month = {sql_str(pe)}" if m.stock and source == "kpi" else ""
        if dim:
            sql = (f"WITH cur AS (\n  SELECT {dim}, {expr} AS v FROM {table}\n  WHERE "
                   f"{_where(it, cur_s, cur_e, source)}{stock_cur} GROUP BY {dim}\n), prev AS (\n"
                   f"  SELECT {dim}, {expr} AS v FROM {table}\n  WHERE {_where(it, ps, pe, source)}{stock_prev} "
                   f"GROUP BY {dim}\n)\nSELECT cur.{dim}, cur.v AS current_value, prev.v AS previous_value,\n"
                   f"       ROUND((cur.v - prev.v) * 1.0 / NULLIF(prev.v, 0), 4) AS change_pct\n"
                   f"FROM cur LEFT JOIN prev ON prev.{dim} = cur.{dim}\nORDER BY change_pct {order}")
            if m.fmt == "pct":
                sql = sql.replace("ROUND((cur.v - prev.v) * 1.0 / NULLIF(prev.v, 0), 4) AS change_pct",
                                  "ROUND(cur.v - prev.v, 4) AS change_pct")
            return sql, {"chart_type": "hbar" if dim in {"product", "customer_name"} else "bar", "x": dim,
                         "y": ["change_pct"], "meta": {"prev": (ps, pe)}}
        prev_sql = (f"(SELECT {expr} FROM {table} WHERE {_where(it, ps, pe, source)}{stock_prev})"
                    if _prev_available(it, ps) else "NULL")
        sql = (f"SELECT\n  (SELECT {expr} FROM {table} WHERE {_where(it, cur_s, cur_e, source)}{stock_cur}) "
               f"AS current_value,\n  {prev_sql} AS previous_value")
        return sql, {"chart_type": "none", "x": "", "y": [], "meta": {"prev": (ps, pe)}}

    stock = f" AND month = {sql_str(it.end)}" if m.stock and source == "kpi" else ""
    if dim:
        limit = it.limit or (10 if dim == "customer_name" else None)
        share = (f",\n       ROUND({expr} * 1.0 / SUM({expr}) OVER (), 4) AS share_of_total"
                 if m.fmt != "pct" and m.key != "avg_order_value" and m.key != "cac" else "")
        sql = (f"SELECT {dim}, {expr} AS {m.key}{share}\nFROM {table}\nWHERE "
               f"{_where(it, it.start, it.end, source)}{stock}\nGROUP BY {dim}\nORDER BY {m.key} {order}"
               + (f"\nLIMIT {limit}" if limit else ""))
        kind = "hbar" if dim in {"product", "customer_name"} else "bar"
        return sql, {"chart_type": kind, "x": dim, "y": [m.key]}

    # Single number for the period plus the prior period for context. Year-to-date style periods
    # compare against the same months last year; others against the immediately preceding period.
    n = months_between(it.start, it.end)
    shift = 12 if (n > 1 and it.start.endswith("-01")) else n
    ps, pe = add_months(it.start, -shift), add_months(it.end, -shift)
    stock_prev = f" AND month = {sql_str(pe)}" if m.stock and source == "kpi" else ""
    prev_sql = (f"(SELECT {expr} FROM {table} WHERE {_where(it, ps, pe, source)}{stock_prev})"
                if _prev_available(it, ps) else "NULL")
    sql = (f"SELECT\n  (SELECT {expr} FROM {table} WHERE {_where(it, it.start, it.end, source)}{stock}) "
           f"AS current_value,\n  {prev_sql} AS previous_value")
    return sql, {"chart_type": "none", "x": "", "y": [], "meta": {"prev": (ps, pe)}}


def build_summary_sql(end: str) -> str:
    prev = add_months(end, -1)
    yago = add_months(end, -12)
    rows = [
        ("Revenue", "revenue"), ("Orders", "orders"), ("Avg order value", "aov"),
        ("Active customers", "active_customers"), ("New customers", "new_customers"),
        ("Churn rate", "churn_rate"), ("CAC", "cac"), ("Marketing spend", "marketing_spend"),
    ]
    union = "\nUNION ALL\n".join(
        f"SELECT '{label}' AS metric, c.{col} AS current_value, p.{col} AS previous_value, "
        f"y.{col} AS year_ago_value FROM m c JOIN m p ON p.month = {sql_str(prev)} "
        f"LEFT JOIN m y ON y.month = {sql_str(yago)} WHERE c.month = {sql_str(end)}"
        for label, col in rows
    )
    return (
        "WITH m AS (\n  SELECT month,\n    ROUND(SUM(revenue), 2) AS revenue,\n    SUM(orders) AS orders,\n"
        "    ROUND(SUM(revenue) * 1.0 / SUM(orders), 2) AS aov,\n    SUM(active_customers) AS active_customers,\n"
        "    SUM(new_customers) AS new_customers,\n"
        "    ROUND(SUM(churned_customers) * 1.0 / SUM(active_customers - new_customers + churned_customers), 4) "
        "AS churn_rate,\n    ROUND(SUM(marketing_spend) * 1.0 / SUM(new_customers), 2) AS cac,\n"
        "    ROUND(SUM(marketing_spend), 2) AS marketing_spend\n  FROM monthly_kpis\n  GROUP BY month\n)\n"
        f"{union}"
    )


def build_target_sql(it: Intent) -> tuple[str, dict[str, Any]]:
    where = f"month BETWEEN {sql_str(it.start)} AND {sql_str(it.end)}"
    if "region" in it.filters:
        where += f" AND region = {sql_str(it.filters['region'])}"
    if it.trend:
        sql = (f"SELECT month, ROUND(SUM(revenue), 2) AS revenue, ROUND(SUM(revenue_target), 2) AS revenue_target,\n"
               f"       ROUND(SUM(revenue) / SUM(revenue_target), 4) AS attainment\nFROM monthly_kpis\nWHERE {where}\n"
               f"GROUP BY month\nORDER BY month")
        return sql, {"chart_type": "line", "x": "month", "y": ["revenue", "revenue_target"]}
    sql = (f"SELECT region, ROUND(SUM(revenue), 2) AS revenue, ROUND(SUM(revenue_target), 2) AS revenue_target,\n"
           f"       ROUND(SUM(revenue) / SUM(revenue_target), 4) AS attainment\nFROM monthly_kpis\nWHERE {where}\n"
           f"GROUP BY region\nORDER BY attainment DESC")
    return sql, {"chart_type": "bar", "x": "region", "y": ["attainment"]}


# --------------------------------------------------------------------------- narrative
def _dim_label(dim: str | None) -> str:
    return {"customer_name": "customer", None: ""}.get(dim, dim or "")


def _scope(it: Intent) -> str:
    parts = []
    for key in ("product", "category", "segment", "region"):
        if key in it.filters:
            parts.append(it.filters[key])
    return f" ({', '.join(parts)})" if parts else ""


def narrate_metric(it: Intent, cols: list[str], rows: list[list[Any]], meta: dict[str, Any]) -> str:
    m = it.metric
    period = period_label(it.start, it.end)
    scope = _scope(it)
    if not rows or all(v is None for v in rows[0]):
        return f"I couldn't find any {m.label.lower()} data{scope} for {period}."

    if it.trend:
        dim = it.dimension
        if dim:
            series: dict[str, list[tuple[str, float]]] = {}
            for month, key, val in rows:
                series.setdefault(key, []).append((month, val or 0))
            changes = []
            for key, pts in series.items():
                first, last = pts[0][1], pts[-1][1]
                changes.append((key, first, last, (last - first) / first if first else 0))
            if m.fmt == "pct":
                changes.sort(key=lambda c: c[2] - c[1], reverse=m.higher_is_better)
            else:
                changes.sort(key=lambda c: c[3], reverse=True)
            best = changes[0]
            verb = "improved" if not m.higher_is_better else "grew"
            head = (f"**{best[0]}** {verb} {m.label.lower()} the most{scope} over {period}, moving from "
                    f"{fmt_value(best[1], m.fmt)} to **{fmt_value(best[2], m.fmt)}** "
                    f"({fmt_change(best[2], best[1], m.fmt)}).")
            bullets = [f"{k}: {fmt_value(f, m.fmt)} → {fmt_value(l, m.fmt)} ({fmt_change(l, f, m.fmt)})"
                       for k, f, l, _ in changes[:5]]
            peaks = []
            for key, pts in series.items():
                pk = (max if m.higher_is_better or m.fmt != "pct" else max)(pts, key=lambda p: p[1])
                peaks.append((key, pk))
            if m.fmt == "pct":
                worst = max(peaks, key=lambda p: p[1][1])
                bullets.append(f"Highest single month: {worst[0]} in {month_label(worst[1][0])} at "
                               f"{fmt_value(worst[1][1], m.fmt)}.")
            return head + "\n\n" + "\n".join(f"- {b}" for b in bullets)

        values = [(r[0], r[1]) for r in rows if r[1] is not None]
        first, last = values[0], values[-1]
        peak = max(values, key=lambda v: v[1])
        low = min(values, key=lambda v: v[1])
        head = (f"{m.label}{scope} went from {fmt_value(first[1], m.fmt)} in {month_label(first[0])} to "
                f"**{fmt_value(last[1], m.fmt)}** in {month_label(last[0])} ({fmt_change(last[1], first[1], m.fmt)}).")
        bullets = [f"Peak: {month_label(peak[0])} at {fmt_value(peak[1], m.fmt)}",
                   f"Low: {month_label(low[0])} at {fmt_value(low[1], m.fmt)}"]
        if len(values) >= 2:
            prev = values[-2]
            bullets.append(f"Latest month vs prior: {fmt_change(last[1], prev[1], m.fmt)} "
                           f"({fmt_value(prev[1], m.fmt)} in {month_label(prev[0])})")
        if m.fmt in {"money", "number"} and not m.stock and m.key not in {"avg_order_value", "cac"}:
            bullets.append(f"Total over the period: {fmt_value(sum(v for _, v in values), m.fmt)}")
        else:
            avg = sum(v for _, v in values) / len(values)
            bullets.append(f"Average over the period: {fmt_value(avg, m.fmt)}")
        return head + "\n\n" + "\n".join(f"- {b}" for b in bullets)

    if it.dimension and it.compare:
        ps, pe = meta["prev"]
        valid = [r for r in rows if r[3] is not None]
        if not valid:
            return f"There isn't comparable prior data for {period}."
        best = valid[0]
        what = "largest increase" if it.order_desc else "weakest change"
        unit = " pts" if m.fmt == "pct" else ""
        def chg(v: float) -> str:
            return f"{v * 100:+.1f}{' pts' if unit else '%'}"
        head = (f"**{best[0]}** had the {what} in {m.label.lower()}{scope}: {chg(best[3])} "
                f"({fmt_value(best[2], m.fmt)} → **{fmt_value(best[1], m.fmt)}**), comparing {period} with "
                f"{period_label(ps, pe)}.")
        bullets = [f"{r[0]}: {fmt_value(r[1], m.fmt)} ({chg(r[3])})" for r in valid[:6]]
        return head + "\n\n" + "\n".join(f"- {b}" for b in bullets)

    if it.dimension:
        dim = _dim_label(it.dimension)
        top = rows[0]
        total = None
        if "share_of_total" in cols and m.fmt != "pct":
            total = top[1] / top[2] if top[2] else None
        lead = "led" if it.order_desc else "was lowest on"
        head = f"**{top[0]}** {lead} {m.label.lower()}{scope} in {period} with **{fmt_value(top[1], m.fmt)}**"
        if "share_of_total" in cols and top[2] is not None:
            head += f" ({top[2] * 100:.1f}% of the total)"
        head += "."
        bullets = []
        for r in rows[1:5]:
            share = f" ({r[2] * 100:.1f}%)" if "share_of_total" in cols and r[2] is not None else ""
            bullets.append(f"{r[0]}: {fmt_value(r[1], m.fmt)}{share}")
        if len(rows) > 5:
            bottom = rows[-1]
            bullets.append(f"{'Lowest' if it.order_desc else 'Highest'} {dim}: {bottom[0]} at "
                           f"{fmt_value(bottom[1], m.fmt)}")
        if total and not it.limit:
            plural = {"category": "categories", "customer": "customers"}.get(dim, dim + "s")
            bullets.append(f"Total across all {plural}: {fmt_value(total, m.fmt)}")
        return head + "\n\n" + "\n".join(f"- {b}" for b in bullets)

    cur, prev = rows[0][0], rows[0][1]
    ps, pe = meta["prev"]
    label = "YoY" if it.compare == "yoy" else ""
    if prev is None:
        return (f"{m.label}{scope} for {period} was **{fmt_value(cur, m.fmt)}**. The data starts in "
                f"{month_label(it.data_first)}, so there is no complete prior period to compare with.")
    head = (f"{m.label}{scope} for {period} was **{fmt_value(cur, m.fmt)}**, {fmt_change(cur, prev, m.fmt)} "
            f"{'year over year ' if label else ''}versus {period_label(ps, pe)} ({fmt_value(prev, m.fmt)}).")
    return head


def narrate_summary(end: str, rows: list[list[Any]]) -> str:
    by = {r[0]: r for r in rows}
    fmts = {"Revenue": "money", "Orders": "number", "Avg order value": "money", "Active customers": "number",
            "New customers": "number", "Churn rate": "pct", "CAC": "money", "Marketing spend": "money"}
    rev = by["Revenue"]
    head = (f"**{month_label(end)} snapshot:** revenue reached **{fmt_money(rev[1])}**, "
            f"{fmt_change(rev[1], rev[2], 'money')} month over month and {fmt_change(rev[1], rev[3], 'money')} "
            f"year over year.")
    bullets = []
    for name in ["Orders", "Avg order value", "Active customers", "New customers", "Churn rate", "CAC"]:
        r = by[name]
        bullets.append(f"{name}: {fmt_value(r[1], fmts[name])} ({fmt_change(r[1], r[2], fmts[name])} MoM)")
    churn = by["Churn rate"]
    if churn[1] is not None and churn[2] is not None and churn[1] > churn[2]:
        bullets.append("Watch item: churn ticked up this month. Ask *churn rate by region over time* to dig in.")
    return head + "\n\n" + "\n".join(f"- {b}" for b in bullets)


def narrate_target(it: Intent, rows: list[list[Any]]) -> str:
    period = period_label(it.start, it.end)
    if not rows:
        return f"No targets found for {period}."
    if it.trend:
        hits = sum(1 for r in rows if r[3] is not None and r[3] >= 1)
        worst = min(rows, key=lambda r: r[3] or 0)
        last = rows[-1]
        return (f"Revenue hit target in **{hits} of {len(rows)} months** over {period}. In {month_label(last[0])} "
                f"attainment was **{last[3] * 100:.1f}%** ({fmt_money(last[1])} vs {fmt_money(last[2])} target).\n\n"
                f"- Weakest month: {month_label(worst[0])} at {worst[3] * 100:.1f}% of target")
    total_rev = sum(r[1] for r in rows)
    total_tgt = sum(r[2] for r in rows)
    att = total_rev / total_tgt if total_tgt else 0
    best, worst = rows[0], rows[-1]
    head = (f"Company revenue was **{att * 100:.1f}% of target** for {period} "
            f"({fmt_money(total_rev)} vs {fmt_money(total_tgt)}).")
    bullets = [f"{r[0]}: {r[3] * 100:.1f}% ({fmt_money(r[1])} vs {fmt_money(r[2])})" for r in rows]
    if worst[3] < 1:
        bullets.append(f"{worst[0]} is furthest behind plan, {fmt_money(worst[2] - worst[1])} short.")
    elif best:
        bullets.append("Every region met or beat its target.")
    return head + "\n\n" + "\n".join(f"- {b}" for b in bullets)


def follow_ups_for(it: Intent) -> list[str]:
    m = it.metric.label.lower()
    if it.kind == "summary":
        return ["How has revenue trended over the last 12 months?", "Which region grew revenue the most last month?",
                "Show churn rate by region over time"]
    if it.kind == "target":
        return ["Show revenue vs target by month this year", "Which products drove revenue last quarter?",
                "What was revenue by region last month?"]
    options = []
    if not it.trend:
        options.append(f"How has {m} trended over the last 12 months?")
    if it.dimension != "region":
        options.append(f"Break down {m} by region")
    if it.dimension != "product" and it.metric.sales_expr:
        options.append(f"Which products drove {m} {('in ' + period_label(it.start, it.end)) if it.start else ''}".strip())
    if it.metric.key != "churn_rate":
        options.append("What is the churn rate by segment?")
    if it.compare != "yoy" and not it.trend:
        options.append(f"How does {m} compare year over year?")
    return options[:3]


HELP_TEXT = (
    "I'm running in **offline demo mode** (no API key), where I understand the common KPI question shapes. "
    "Try asking about **revenue, orders, average order value, active/new/churned customers, churn rate, "
    "marketing spend, CAC or targets**, optionally:\n\n"
    "- broken down **by region, product, category, segment, channel** or **top customers**\n"
    "- **over time** (\"trend over the last 12 months\")\n"
    "- **compared** month over month or year over year\n"
    "- for a period: *last month*, *Q3 2025*, *this year*, *March 2026*, *last 6 months*\n\n"
    "Add an `ANTHROPIC_API_KEY` to let Claude answer any free-form question."
)


# --------------------------------------------------------------------------- agent
class MockAgent:
    mode = "mock"
    model = "offline-sql-engine"

    def __init__(self, warehouse: Warehouse, delay: float = 0.0) -> None:
        self.warehouse = warehouse
        self.delay = delay
        first, last = warehouse.data_range()
        products = [r[0] for r in warehouse.query("SELECT name FROM products").rows]
        categories = [r[0] for r in warehouse.query("SELECT DISTINCT category FROM products").rows]
        self.parser = QuestionParser(first, last, products, categories)

    def _pause(self) -> None:
        if self.delay:
            time.sleep(self.delay)

    def run(self, question: str, conversation: ConversationState) -> Iterator[Event]:
        started = time.perf_counter()
        executor = ToolExecutor(self.warehouse)
        steps: list[dict[str, Any]] = []
        yield {"type": "status", "message": "Reading the question"}
        it = self.parser.parse(question)
        self._pause()

        if it.kind in {"help", "unknown"}:
            text = HELP_TEXT if it.kind == "help" else (
                "I couldn't map that question to the KPI warehouse. " + HELP_TEXT.split("question shapes. ", 1)[1])
            yield {"type": "answer", "text": text}
            yield {"type": "final", "turn": build_final_turn(
                question=question, answer=text, executor=executor, steps=steps, started=started, mode=self.mode,
                model=self.model, default_follow_ups=["Give me an executive summary of last month",
                                                      "Revenue by region this year",
                                                      "How has churn trended over the last 12 months?"])}
            return

        # Step 1: schema inspection, like the real agent would do.
        table = "monthly_kpis" if it.kind != "metric" or not uses_sales(it) else "sales"
        for event in self._tool(executor, steps, "describe_table", {"table": table}, "Inspecting schema"):
            yield event

        # Step 2: SQL.
        meta: dict[str, Any] = {}
        if it.kind == "summary":
            it.start = it.end = self.parser.last
            sql, chart = build_summary_sql(self.parser.last), {"chart_type": "hbar", "x": "metric", "y": []}
            purpose = f"Compute headline KPIs for {month_label(it.end)} vs the prior month and a year ago"
        elif it.kind == "target":
            if not it.period_explicit and not it.trend:
                it.start, it.end = add_months(self.parser.last, -2), self.parser.last
            sql, chart = build_target_sql(it)
            purpose = f"Compare revenue with target for {period_label(it.start, it.end)}"
        else:
            sql, chart = build_metric_sql(it)
            meta = chart.pop("meta", {})
            by = f" by {_dim_label(it.dimension)}" if it.dimension else ""
            how = " per month" if it.trend else (" vs prior period" if it.compare or not it.dimension else "")
            purpose = f"{it.metric.label}{_scope(it)}{by}{how}, {period_label(it.start, it.end)}"

        outcome = None
        for event in self._tool(executor, steps, "run_sql", {"sql": sql, "purpose": purpose}, purpose):
            if event.get("type") == "tool_result":
                outcome = event
            yield event
        if not outcome or not outcome.get("ok"):
            text = f"The query failed: {outcome.get('error') if outcome else 'unknown error'}"
            yield {"type": "error", "message": text}
            return
        result = list(executor.results.values())[-1]

        # Step 3: presentation.
        if it.kind == "summary":
            answer = narrate_summary(it.end, result.rows)
            chart = {"chart_type": "none", "x": "metric", "y": []}
        elif it.kind == "target":
            answer = narrate_target(it, result.rows)
        else:
            answer = narrate_metric(it, result.columns, result.rows, meta)
        if it.assumptions:
            answer += "\n\n_" + "; ".join(a[0].upper() + a[1:] for a in it.assumptions) + "._"

        present = {"result_id": result.result_id, "chart_type": chart.get("chart_type", "none"),
                   "x": chart.get("x", ""), "y": chart.get("y", []), "group": chart.get("group"),
                   "title": purpose, "follow_up_questions": follow_ups_for(it)}
        for event in self._tool(executor, steps, "present_results", present, "Preparing chart"):
            yield event

        yield {"type": "answer", "text": answer}
        yield {"type": "final", "turn": build_final_turn(
            question=question, answer=answer, executor=executor, steps=steps, started=started, mode=self.mode,
            model=self.model)}

    def _tool(self, executor: ToolExecutor, steps: list[dict[str, Any]], name: str, args: dict[str, Any],
              label: str) -> Iterator[Event]:
        call_id = f"mock_{len(steps) + 1}"
        yield {"type": "tool_call", "id": call_id, "tool": name, "label": label, "sql": args.get("sql")}
        self._pause()
        outcome = executor.execute(name, args)
        info = {"tool": name, "label": label, "ok": not outcome.is_error, **outcome.event}
        steps.append({k: v for k, v in info.items() if k != "result"})
        yield {"type": "tool_result", "id": call_id, **info}
