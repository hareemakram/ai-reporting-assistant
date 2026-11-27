import pytest

from app.agent.mock_agent import MockAgent, add_months, fmt_money


@pytest.fixture(scope="module")
def agent(warehouse):
    return MockAgent(warehouse)


def ask(agent, conv, q):
    events = list(agent.run(q, conv))
    finals = [e for e in events if e["type"] == "final"]
    assert finals, events
    return events, finals[0]["turn"]


def scalar(warehouse, sql):
    return warehouse.query(sql).rows[0][0]


def test_event_stream_shape(agent, conv):
    events, turn = ask(agent, conv, "What was total revenue last month?")
    types = [e["type"] for e in events]
    assert types[0] == "status" and types[-2:] == ["answer", "final"]
    assert "tool_call" in types and "tool_result" in types
    assert turn["sql"].upper().startswith("SELECT") and turn["mode"] == "mock"


def test_latest_month_revenue_matches_sql(agent, conv, warehouse):
    _, turn = ask(agent, conv, "What was total revenue last month?")
    expected = scalar(warehouse, "SELECT SUM(revenue) FROM monthly_kpis WHERE month = (SELECT MAX(month) FROM monthly_kpis)")
    assert fmt_money(expected) in turn["answer"]
    assert turn["result"]["rows"][0][0] == pytest.approx(expected, abs=0.01)


def test_revenue_by_region_this_year(agent, conv, warehouse):
    _, turn = ask(agent, conv, "Revenue by region this year")
    top = warehouse.query("SELECT region, SUM(revenue) r FROM monthly_kpis WHERE month >= '2026-01' "
                          "GROUP BY region ORDER BY r DESC LIMIT 1").rows[0]
    assert f"**{top[0]}**" in turn["answer"] and fmt_money(top[1]) in turn["answer"]
    assert turn["chart"]["type"] == "bar" and len(turn["result"]["rows"]) == 5


def test_trend_returns_twelve_months_and_line_chart(agent, conv):
    _, turn = ask(agent, conv, "How has revenue trended over the last 12 months?")
    months = [r[0] for r in turn["result"]["rows"]]
    assert len(months) == 12 and months[-1] == "2026-10" and months[0] == add_months("2026-10", -11)
    assert turn["chart"]["type"] == "line"


def test_grouped_trend_has_series_per_region(agent, conv):
    _, turn = ask(agent, conv, "Show churn rate by region over time")
    assert len(turn["chart"]["datasets"]) == 5 and turn["chart"]["format"] == "percent_fraction"


def test_churn_rate_is_recomputed_not_averaged(agent, conv, warehouse):
    _, turn = ask(agent, conv, "What was the churn rate in July 2025?")
    churned, base = warehouse.query(
        "SELECT SUM(churned_customers), SUM(active_customers - new_customers + churned_customers) "
        "FROM monthly_kpis WHERE month = '2025-07'").rows[0]
    assert turn["result"]["rows"][0][0] == pytest.approx(round(churned / base, 4))
    assert f"{churned / base * 100:.1f}%" in turn["answer"]


def test_top_n_products(agent, conv):
    _, turn = ask(agent, conv, "Top 3 products by revenue in Q3 2026")
    assert len(turn["result"]["rows"]) == 3
    assert "2026-07" in turn["sql"] and "2026-09" in turn["sql"]


def test_region_growth_comparison(agent, conv):
    _, turn = ask(agent, conv, "Which region grew revenue the most last month?")
    assert turn["result"]["columns"] == ["region", "current_value", "previous_value", "change_pct"]
    changes = [r[3] for r in turn["result"]["rows"]]
    assert changes == sorted(changes, reverse=True)


def test_segment_churn(agent, conv):
    _, turn = ask(agent, conv, "What is the churn rate by segment?")
    rows = {r[0]: r[1] for r in turn["result"]["rows"]}
    assert rows["SMB"] > rows["Mid-Market"] > rows["Enterprise"]


def test_targets(agent, conv):
    _, turn = ask(agent, conv, "Did we hit our revenue targets last quarter?")
    assert "attainment" in turn["result"]["columns"] and "of target" in turn["answer"]


def test_executive_summary(agent, conv):
    _, turn = ask(agent, conv, "Give me an executive summary of last month")
    assert {r[0] for r in turn["result"]["rows"]} >= {"Revenue", "Churn rate", "CAC"}
    assert "snapshot" in turn["answer"]


def test_incomplete_prior_period_is_not_compared(agent, conv):
    _, turn = ask(agent, conv, "What was revenue in 2025?")
    assert "no complete prior period" in turn["answer"]


def test_yoy(agent, conv):
    _, turn = ask(agent, conv, "Revenue vs last year")
    assert "year over year" in turn["answer"] and "2025-10" in turn["sql"]


def test_unknown_question_gets_help(agent, conv):
    events, turn = ask(agent, conv, "What's the weather in Paris?")
    assert "couldn't map" in turn["answer"] and turn["result"] is None
    assert not any(e["type"] == "tool_call" for e in events)


@pytest.mark.parametrize("q", [
    "orders in Europe last 6 months", "AOV year over year", "What's the CAC trend?", "revenue by category",
    "Marketing spend by channel this year", "Who are our top customers?", "How did Insight AI revenue trend since launch?",
    "how many active customers do we have", "new customers by region in March 2026", "compare revenue by segment",
    "Which product categories are growing fastest?", "revenue ytd", "churned customers in Q2 2025",
])
def test_question_shapes_produce_valid_sql(agent, conv, q):
    events, turn = ask(agent, conv, q)
    assert not [e for e in events if e["type"] == "error"]
    assert turn["result"] and turn["result"]["row_count"] > 0
    assert "n/a" not in turn["answer"]
