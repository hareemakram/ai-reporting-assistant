from app.charts import build_chart, infer_chart, value_format
from app.db import QueryResult


def make(columns, rows):
    return QueryResult("r1", "SELECT 1", columns, rows, len(rows), False, 1.0)


def test_time_series_is_line():
    spec = infer_chart(make(["month", "revenue"], [["2026-01", 10.0], ["2026-02", 12.0]]))
    assert spec["type"] == "line" and spec["format"] == "currency" and spec["labels"] == ["2026-01", "2026-02"]


def test_long_format_pivots_into_series():
    rows = [["2026-01", "EU", 1.0], ["2026-01", "NA", 2.0], ["2026-02", "EU", 3.0], ["2026-02", "NA", 5.0]]
    spec = infer_chart(make(["month", "region", "revenue"], rows))
    assert spec["type"] == "line"
    assert [d["label"] for d in spec["datasets"]] == ["NA", "EU"]  # biggest first
    assert spec["datasets"][0]["data"] == [2.0, 5.0]


def test_categories_are_bars():
    many = [[f"p{i}", float(i)] for i in range(10)]
    assert infer_chart(make(["product", "revenue"], many))["type"] == "hbar"
    assert infer_chart(make(["region", "orders"], many[:4]))["type"] == "bar"


def test_single_value_has_no_chart():
    assert infer_chart(make(["revenue"], [[1.0]])) is None


def test_requested_chart_used_when_valid_and_ignored_when_not():
    res = make(["region", "revenue"], [["EU", 1.0], ["NA", 2.0]])
    assert build_chart(res, {"chart_type": "doughnut", "x": "region", "y": ["revenue"]})["type"] == "doughnut"
    assert build_chart(res, {"chart_type": "bar", "x": "missing", "y": ["revenue"]})["type"] == "bar"
    assert build_chart(res, {"chart_type": "none", "x": "region", "y": []}) is None


def test_value_format():
    assert value_format("churn_rate", [0.02]) == "percent_fraction"
    assert value_format("growth_pct", [12.5]) == "percent"
    assert value_format("cac", [500]) == "currency"
    assert value_format("orders", [5]) == "number"
