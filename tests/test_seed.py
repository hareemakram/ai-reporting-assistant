import sqlite3


def test_tables_populated(db_path):
    conn = sqlite3.connect(db_path)
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ["regions", "products", "customers", "orders", "order_items", "monthly_kpis"]}
    assert counts["regions"] == 5
    assert counts["products"] == 12
    assert counts["monthly_kpis"] == 24 * 5
    assert counts["orders"] > 20_000


def test_monthly_kpis_match_raw_tables(db_path):
    conn = sqlite3.connect(db_path)
    kpi = dict(conn.execute("SELECT month, ROUND(SUM(revenue), 0) FROM monthly_kpis GROUP BY month"))
    raw = dict(conn.execute("SELECT month, ROUND(SUM(revenue), 0) FROM sales WHERE status = 'completed' GROUP BY month"))
    assert kpi.keys() == raw.keys()
    for month in kpi:
        assert abs(kpi[month] - raw[month]) <= 2, month
    orders_kpi = conn.execute("SELECT SUM(orders) FROM monthly_kpis").fetchone()[0]
    orders_raw = conn.execute("SELECT COUNT(*) FROM orders WHERE status = 'completed'").fetchone()[0]
    assert orders_kpi == orders_raw


def test_customer_flow_is_consistent(db_path):
    conn = sqlite3.connect(db_path)
    rows = conn.execute("SELECT region, month, active_customers, new_customers, churned_customers FROM monthly_kpis "
                        "ORDER BY region, month").fetchall()
    prev = {}
    for region, month, active, new, churned in rows:
        if region in prev:
            assert active == prev[region] + new - churned
        prev[region] = active


def test_stories_present(db_path):
    conn = sqlite3.connect(db_path)
    eu = dict(conn.execute("SELECT month, churn_rate FROM monthly_kpis WHERE region = 'Europe'"))
    spike = sum(eu[m] for m in ("2025-06", "2025-07", "2025-08")) / 3
    before = sum(eu[m] for m in ("2025-02", "2025-03", "2025-04", "2025-05")) / 4
    assert spike > 1.6 * before  # price-change churn spike
    ai_before = conn.execute("SELECT COUNT(*) FROM sales WHERE product = 'Insight AI' AND month < '2025-09'").fetchone()[0]
    assert ai_before == 0  # launched Sep 2025


def test_generation_is_deterministic(tmp_path, db_path):
    from app.seed import generate
    other = generate(tmp_path / "again.db")
    q = "SELECT ROUND(SUM(revenue), 2), SUM(orders) FROM monthly_kpis"
    assert sqlite3.connect(other).execute(q).fetchone() == sqlite3.connect(db_path).execute(q).fetchone()
