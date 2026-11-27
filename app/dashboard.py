"""Queries behind the KPI dashboard (tiles, sparklines and overview charts)."""

from __future__ import annotations

from typing import Any

from app.db import Warehouse

MONTHLY_SQL = """
SELECT month,
       ROUND(SUM(revenue), 2)                                         AS revenue,
       SUM(orders)                                                    AS orders,
       ROUND(SUM(revenue) * 1.0 / SUM(orders), 2)                     AS avg_order_value,
       SUM(active_customers)                                          AS active_customers,
       SUM(new_customers)                                             AS new_customers,
       ROUND(SUM(churned_customers) * 1.0 /
             SUM(active_customers - new_customers + churned_customers), 4) AS churn_rate,
       ROUND(SUM(marketing_spend) * 1.0 / SUM(new_customers), 2)      AS cac,
       ROUND(SUM(revenue) * 1.0 / SUM(revenue_target), 4)             AS target_attainment
FROM monthly_kpis
GROUP BY month
ORDER BY month
"""

TILES = [
    # key, label, format, higher_is_better
    ("revenue", "Revenue", "currency", True),
    ("orders", "Orders", "number", True),
    ("avg_order_value", "Avg order value", "currency", True),
    ("active_customers", "Active customers", "number", True),
    ("new_customers", "New customers", "number", True),
    ("churn_rate", "Churn rate", "percent_fraction", False),
    ("cac", "Customer acquisition cost", "currency", False),
    ("target_attainment", "Revenue vs target", "percent_fraction", True),
]


def build_dashboard(warehouse: Warehouse) -> dict[str, Any]:
    monthly = warehouse.query(MONTHLY_SQL)
    cols = monthly.columns
    rows = [dict(zip(cols, r)) for r in monthly.rows]
    latest, prev = rows[-1], rows[-2]
    year_ago = rows[-13] if len(rows) >= 13 else None
    spark = rows[-12:]

    tiles = []
    for key, label, fmt, better in TILES:
        cur, before = latest[key], prev[key]
        if fmt == "percent_fraction":
            change = round((cur - before) * 100, 4)  # percentage points
            change_unit = "pts"
        else:
            change = round((cur - before) / before * 100, 4) if before else None
            change_unit = "%"
        yoy = None
        if year_ago and year_ago[key]:
            yoy = round((cur - year_ago[key]) * 100, 2) if fmt == "percent_fraction" else \
                round((cur - year_ago[key]) / year_ago[key] * 100, 2)
        tiles.append({
            "key": key, "label": label, "format": fmt, "value": cur, "previous": before,
            "change": change, "change_unit": change_unit, "yoy_change": yoy, "higher_is_better": better,
            "spark": [r[key] for r in spark], "spark_labels": [r["month"] for r in spark],
        })

    last12_start = spark[0]["month"]
    region_rev = warehouse.query(
        "SELECT month, region, ROUND(revenue, 2) AS revenue FROM monthly_kpis "
        f"WHERE month >= '{last12_start}' ORDER BY month, region")
    regions: dict[str, list[float]] = {}
    months: list[str] = []
    for month, region, revenue in region_rev.rows:
        if month not in months:
            months.append(month)
        regions.setdefault(region, []).append(revenue)

    q_start = rows[-3]["month"]
    category = warehouse.query(
        "SELECT category, ROUND(SUM(revenue), 2) AS revenue FROM sales "
        f"WHERE status = 'completed' AND month >= '{q_start}' GROUP BY category ORDER BY revenue DESC")
    products = warehouse.query(
        "SELECT product, ROUND(SUM(revenue), 2) AS revenue FROM sales "
        f"WHERE status = 'completed' AND month = '{latest['month']}' GROUP BY product ORDER BY revenue DESC LIMIT 6")
    region_latest = warehouse.query(
        "SELECT region, ROUND(revenue, 2) AS revenue, ROUND(revenue / revenue_target, 4) AS attainment, "
        "churn_rate FROM monthly_kpis "
        f"WHERE month = '{latest['month']}' ORDER BY revenue DESC")

    return {
        "latest_month": latest["month"],
        "previous_month": prev["month"],
        "first_month": rows[0]["month"],
        "tiles": tiles,
        "charts": {
            "revenue_by_region": {"labels": months, "series": [{"label": k, "data": v} for k, v in regions.items()]},
            "revenue_trend": {"labels": [r["month"] for r in rows], "revenue": [r["revenue"] for r in rows],
                              "churn_rate": [r["churn_rate"] for r in rows]},
            "category_mix": {"labels": [r[0] for r in category.rows], "data": [r[1] for r in category.rows],
                             "period_start": q_start, "period_end": latest["month"]},
            "top_products": {"labels": [r[0] for r in products.rows], "data": [r[1] for r in products.rows]},
            "regions_latest": [dict(zip(region_latest.columns, r)) for r in region_latest.rows],
        },
    }


SUGGESTIONS = [
    {"category": "Overview", "question": "Give me an executive summary of last month"},
    {"category": "Trends", "question": "How has revenue trended over the last 12 months?"},
    {"category": "Regions", "question": "Which region grew revenue the most last month?"},
    {"category": "Churn", "question": "Show churn rate by region over time"},
    {"category": "Products", "question": "Top 5 products by revenue this quarter"},
    {"category": "Targets", "question": "Did we hit our revenue targets last quarter?"},
    {"category": "Customers", "question": "What is the churn rate by segment?"},
    {"category": "Marketing", "question": "What's the CAC trend over the last 12 months?"},
    {"category": "Launches", "question": "How did Insight AI revenue trend since launch?"},
    {"category": "Growth", "question": "How does revenue compare year over year?"},
]
