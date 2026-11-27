"""Generate a realistic, deterministic KPI warehouse in SQLite.

The data tells a few stories the assistant can discover:
  * steady company growth with a Nov/Dec holiday peak and a January dip,
  * Asia Pacific is the fastest-growing region,
  * Europe had a churn spike in Jun-Aug 2025 after a price change,
  * the "Insight AI" product launched in Sep 2025 and ramps quickly,
  * SMB customers churn far more than Enterprise customers.

Run directly:  python -m app.seed  [--db path] [--force]
"""

from __future__ import annotations

import argparse
import math
import random
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from app.config import get_settings

SEED = 20241101
START = date(2024, 11, 1)
N_MONTHS = 24  # Nov 2024 .. Oct 2026

REGIONS = [
    # name, code, base new customers / month, monthly growth of acquisition
    ("North America", "NA", 34, 0.012),
    ("Europe", "EU", 26, 0.010),
    ("Asia Pacific", "APAC", 16, 0.045),
    ("Latin America", "LATAM", 9, 0.020),
    ("Middle East & Africa", "MEA", 6, 0.018),
]

SEGMENTS = {
    # weight, monthly order rate, base monthly churn probability, qty multiplier
    "Enterprise": (0.18, 1.9, 0.008, 3.0),
    "Mid-Market": (0.34, 1.25, 0.018, 1.7),
    "SMB": (0.48, 0.75, 0.042, 1.0),
}

PRODUCTS = [
    # name, category, list price, launch month (YYYY-MM) or None, popularity
    ("Analytics Pro", "Software", 1200.0, None, 1.0),
    ("Insight Cloud", "Software", 850.0, None, 1.3),
    ("DataSync Connector", "Software", 320.0, None, 1.1),
    ("Insight AI", "Software", 1500.0, "2025-09", 0.0),  # ramps after launch
    ("Edge Gateway", "Hardware", 2400.0, None, 0.45),
    ("Sensor Kit", "Hardware", 410.0, None, 0.7),
    ("Secure Vault Appliance", "Hardware", 4800.0, None, 0.18),
    ("Onboarding Package", "Services", 2000.0, None, 0.35),
    ("Premium Support", "Services", 650.0, None, 0.8),
    ("Training Workshop", "Services", 900.0, None, 0.4),
    ("Starter Plan", "Subscriptions", 99.0, None, 1.6),
    ("Team Plan", "Subscriptions", 299.0, None, 1.2),
]

CHANNELS = ["Paid Search", "Social", "Events", "Content", "Partners"]

SEASONALITY = {1: 0.84, 2: 0.9, 3: 1.0, 4: 0.98, 5: 1.0, 6: 0.97, 7: 0.93, 8: 0.92, 9: 1.03, 10: 1.06, 11: 1.22, 12: 1.33}

COMPANY_PREFIX = [
    "Acme", "Globex", "Initech", "Umbrella", "Stark", "Wayne", "Hooli", "Vandelay", "Soylent", "Tyrell",
    "Cyberdyne", "Wonka", "Aperture", "Black Mesa", "Massive", "Nimbus", "Orbit", "Pinnacle", "Quantum",
    "Redwood", "Summit", "Atlas", "Beacon", "Cobalt", "Delta", "Evergreen", "Falcon", "Granite", "Horizon",
    "Ion", "Juniper", "Keystone", "Lumen", "Meridian", "Northwind", "Oakridge", "Polar", "Quartz", "Riverbend",
]
COMPANY_MIDDLE = ["Pacific", "Global", "United", "Prime", "Silver", "Blue", "Bright", "Metro", "Coastal", "Royal",
                  "Smart", "Next", "Peak", "First", "Union", "Alpine", "Sterling", "Harbor", "Vertex", "Crescent"]
COMPANY_SUFFIX = ["Labs", "Systems", "Group", "Holdings", "Analytics", "Retail", "Logistics", "Health", "Foods",
                  "Energy", "Media", "Partners", "Industries", "Networks", "Capital", "Studios"]

SCHEMA_SQL = """
CREATE TABLE regions (
    region_id   INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    code        TEXT NOT NULL UNIQUE
);
CREATE TABLE products (
    product_id  INTEGER PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    category    TEXT NOT NULL,
    list_price  REAL NOT NULL,
    launch_date TEXT NOT NULL
);
CREATE TABLE customers (
    customer_id INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    region_id   INTEGER NOT NULL REFERENCES regions(region_id),
    segment     TEXT NOT NULL CHECK (segment IN ('Enterprise','Mid-Market','SMB')),
    signup_date TEXT NOT NULL,
    churn_date  TEXT
);
CREATE TABLE orders (
    order_id    INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(customer_id),
    order_date  TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('completed','refunded','cancelled'))
);
CREATE TABLE order_items (
    order_item_id INTEGER PRIMARY KEY,
    order_id      INTEGER NOT NULL REFERENCES orders(order_id),
    product_id    INTEGER NOT NULL REFERENCES products(product_id),
    quantity      INTEGER NOT NULL,
    unit_price    REAL NOT NULL,
    discount_pct  REAL NOT NULL DEFAULT 0
);
CREATE TABLE marketing_spend (
    month     TEXT NOT NULL,
    region_id INTEGER NOT NULL REFERENCES regions(region_id),
    channel   TEXT NOT NULL,
    spend     REAL NOT NULL,
    PRIMARY KEY (month, region_id, channel)
);
CREATE TABLE revenue_targets (
    month          TEXT NOT NULL,
    region_id      INTEGER NOT NULL REFERENCES regions(region_id),
    revenue_target REAL NOT NULL,
    PRIMARY KEY (month, region_id)
);
CREATE TABLE monthly_kpis (
    month             TEXT NOT NULL,
    region            TEXT NOT NULL,
    revenue           REAL NOT NULL,
    orders            INTEGER NOT NULL,
    avg_order_value   REAL NOT NULL,
    new_customers     INTEGER NOT NULL,
    churned_customers INTEGER NOT NULL,
    active_customers  INTEGER NOT NULL,
    churn_rate        REAL NOT NULL,
    marketing_spend   REAL NOT NULL,
    cac               REAL,
    revenue_target    REAL NOT NULL,
    PRIMARY KEY (month, region)
);
CREATE INDEX idx_orders_date ON orders(order_date);
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_items_order ON order_items(order_id);
CREATE INDEX idx_items_product ON order_items(product_id);
CREATE INDEX idx_customers_region ON customers(region_id);

-- Convenience view: one row per line item with everything joined, revenue net of discount.
CREATE VIEW sales AS
SELECT
    oi.order_item_id,
    o.order_id,
    o.order_date,
    substr(o.order_date, 1, 7)                                 AS month,
    o.status,
    c.customer_id,
    c.name                                                     AS customer_name,
    c.segment,
    r.name                                                     AS region,
    p.name                                                     AS product,
    p.category,
    oi.quantity,
    oi.unit_price,
    oi.discount_pct,
    ROUND(oi.quantity * oi.unit_price * (1 - oi.discount_pct / 100.0), 2) AS revenue
FROM order_items oi
JOIN orders o    ON o.order_id = oi.order_id
JOIN customers c ON c.customer_id = o.customer_id
JOIN regions r   ON r.region_id = c.region_id
JOIN products p  ON p.product_id = oi.product_id;
"""


def month_start(i: int) -> date:
    y = START.year + (START.month - 1 + i) // 12
    m = (START.month - 1 + i) % 12 + 1
    return date(y, m, 1)


def month_end(d: date) -> date:
    nxt = date(d.year + (d.month // 12), d.month % 12 + 1, 1)
    return nxt - timedelta(days=1)


def ym(d: date) -> str:
    return d.strftime("%Y-%m")


def _poisson(rng: random.Random, lam: float) -> int:
    # Knuth's algorithm; lam is small here.
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def _random_day(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, (end - start).days))


def generate(db_path: Path, force: bool = False) -> Path:
    db_path = Path(db_path)
    if db_path.exists():
        if not force:
            return db_path
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    rng = random.Random(SEED)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA_SQL)

    # --- dimensions --------------------------------------------------------
    conn.executemany(
        "INSERT INTO regions(region_id, name, code) VALUES (?,?,?)",
        [(i + 1, r[0], r[1]) for i, r in enumerate(REGIONS)],
    )
    region_ids = {r[0]: i + 1 for i, r in enumerate(REGIONS)}
    product_rows = []
    for i, (name, cat, price, launch, _pop) in enumerate(PRODUCTS):
        product_rows.append((i + 1, name, cat, price, (launch + "-01") if launch else "2022-01-01"))
    conn.executemany("INSERT INTO products VALUES (?,?,?,?,?)", product_rows)

    # --- customers ---------------------------------------------------------
    customers: list[dict] = []
    used_names: set[str] = set()

    def new_customer(region: str, signup: date) -> dict:
        seg = rng.choices(list(SEGMENTS), weights=[v[0] for v in SEGMENTS.values()])[0]
        while True:
            if rng.random() < 0.35:
                name = f"{rng.choice(COMPANY_PREFIX)} {rng.choice(COMPANY_SUFFIX)}"
            else:
                name = f"{rng.choice(COMPANY_PREFIX)} {rng.choice(COMPANY_MIDDLE)} {rng.choice(COMPANY_SUFFIX)}"
            if name in used_names:
                name = f"{name} {rng.randint(2, 99)}"
            if name not in used_names:
                used_names.add(name)
                break
        c = {"id": len(customers) + 1, "name": name, "region": region, "segment": seg,
             "signup": signup, "churn": None}
        customers.append(c)
        return c

    # Existing base before the reporting window.
    for region, _code, base_new, _g in REGIONS:
        for _ in range(base_new * 14):
            new_customer(region, _random_day(rng, date(2023, 1, 1), date(2024, 10, 31)))

    for i in range(N_MONTHS):
        ms = month_start(i)
        me = month_end(ms)
        for region, _code, base_new, growth in REGIONS:
            lam = base_new * (1 + growth) ** i * (0.9 + 0.2 * rng.random())
            if ms.month in (1, 8):
                lam *= 0.85
            for _ in range(_poisson(rng, lam) if lam < 30 else int(rng.gauss(lam, math.sqrt(lam)))):
                new_customer(region, _random_day(rng, ms, me))

    # Churn simulation month by month.
    for i in range(N_MONTHS):
        ms = month_start(i)
        me = month_end(ms)
        for c in customers:
            if c["churn"] is not None or c["signup"] > me or c["signup"] >= ms:
                continue
            p = SEGMENTS[c["segment"]][2]
            if c["region"] == "Europe" and ym(ms) in {"2025-06", "2025-07", "2025-08"}:
                p *= 2.6  # price change backlash
            if c["region"] == "Asia Pacific":
                p *= 0.8
            if ym(ms) >= "2025-10":
                p *= 0.9  # retention program after the spike
            if rng.random() < p:
                c["churn"] = _random_day(rng, ms, me)

    conn.executemany(
        "INSERT INTO customers VALUES (?,?,?,?,?,?)",
        [(c["id"], c["name"], region_ids[c["region"]], c["segment"], c["signup"].isoformat(),
          c["churn"].isoformat() if c["churn"] else None) for c in customers],
    )

    # --- orders ------------------------------------------------------------
    order_rows, item_rows = [], []
    product_pop = {p[0]: p[4] for p in PRODUCTS}
    for i in range(N_MONTHS):
        ms = month_start(i)
        me = month_end(ms)
        season = SEASONALITY[ms.month]
        trend = 1 + 0.003 * i
        months_since_ai = i - 10  # Insight AI launches at index 10 (2025-09)
        weights = []
        for pid, (name, _cat, _price, _launch, pop) in enumerate(PRODUCTS, start=1):
            if name == "Insight AI":
                pop = 0.0 if months_since_ai < 0 else min(1.6, 0.25 + 0.12 * months_since_ai)
            if name == "Starter Plan":
                pop = max(0.6, pop - 0.03 * i)  # customers upgrade over time
            weights.append(pop)
        for c in customers:
            if c["signup"] > me or (c["churn"] is not None and c["churn"] < ms):
                continue
            _w, rate, _churn, qty_mult = SEGMENTS[c["segment"]]
            regional = 1.08 if c["region"] == "Asia Pacific" else 1.0
            n_orders = _poisson(rng, rate * season * trend * regional)
            first_day = max(ms, c["signup"])
            last_day = min(me, c["churn"]) if c["churn"] else me
            if last_day < first_day:
                continue
            for _ in range(n_orders):
                order_id = len(order_rows) + 1
                roll = rng.random()
                status = "completed" if roll < 0.952 else ("refunded" if roll < 0.982 else "cancelled")
                order_rows.append((order_id, c["id"], _random_day(rng, first_day, last_day).isoformat(), status))
                for pid in set(rng.choices(range(1, len(PRODUCTS) + 1), weights=weights, k=rng.choice([1, 1, 2, 2, 3]))):
                    price = PRODUCTS[pid - 1][2]
                    qty = max(1, int(rng.expovariate(1 / (qty_mult * 1.6)) + 1))
                    if PRODUCTS[pid - 1][1] == "Hardware":
                        qty = max(1, qty // 2)
                    discount = 0.0
                    if c["segment"] == "Enterprise":
                        discount = rng.choice([0, 5, 10, 10, 15, 20])
                    elif c["segment"] == "Mid-Market":
                        discount = rng.choice([0, 0, 5, 10])
                    if c["region"] == "Europe" and ym(ms) >= "2025-06":
                        price *= 1.08  # the price increase
                    item_rows.append((len(item_rows) + 1, order_id, pid, qty, round(price, 2), float(discount)))
    conn.executemany("INSERT INTO orders VALUES (?,?,?,?)", order_rows)
    conn.executemany("INSERT INTO order_items VALUES (?,?,?,?,?,?)", item_rows)

    # --- marketing spend & targets -----------------------------------------
    spend_rows = []
    for i in range(N_MONTHS):
        m = ym(month_start(i))
        for region, _code, base_new, growth in REGIONS:
            budget = base_new * 520 * (1 + growth * 0.8) ** i * SEASONALITY[month_start(i).month] ** 0.5
            shares = [0.34, 0.2, 0.18, 0.14, 0.14]
            for ch, share in zip(CHANNELS, shares):
                spend_rows.append((m, region_ids[region], ch, round(budget * share * (0.85 + 0.3 * rng.random()), 2)))
    conn.executemany("INSERT INTO marketing_spend VALUES (?,?,?,?)", spend_rows)
    conn.commit()

    _build_monthly_kpis(conn, rng, region_ids)
    conn.commit()
    conn.execute("VACUUM")
    conn.close()
    return db_path


def _build_monthly_kpis(conn: sqlite3.Connection, rng: random.Random, region_ids: dict[str, int]) -> None:
    """Derive the monthly_kpis summary table from the raw tables so the two always agree."""
    rev = defaultdict(float)
    orders = defaultdict(int)
    for month, region, revenue, n in conn.execute(
        """SELECT s.month, s.region, SUM(s.revenue), COUNT(DISTINCT s.order_id)
           FROM sales s WHERE s.status = 'completed' GROUP BY 1, 2"""
    ):
        rev[(month, region)] = revenue
        orders[(month, region)] = n
    spend = {(m, r): v for m, r, v in conn.execute(
        "SELECT ms.month, r.name, SUM(ms.spend) FROM marketing_spend ms JOIN regions r USING(region_id) GROUP BY 1, 2")}

    cust = conn.execute(
        "SELECT r.name, c.signup_date, c.churn_date FROM customers c JOIN regions r USING(region_id)").fetchall()

    rows, target_rows = [], []
    for i in range(N_MONTHS):
        ms = month_start(i)
        me = month_end(ms)
        m = ym(ms)
        for region, _code, _b, growth in REGIONS:
            start_active = sum(1 for r, s, ch in cust if r == region and s < ms.isoformat()
                               and (ch is None or ch >= ms.isoformat()))
            new = sum(1 for r, s, _ch in cust if r == region and ms.isoformat() <= s <= me.isoformat())
            churned = sum(1 for r, _s, ch in cust if r == region and ch and ms.isoformat() <= ch <= me.isoformat())
            active_end = start_active + new - churned
            revenue = round(rev.get((m, region), 0.0), 2)
            n_orders = orders.get((m, region), 0)
            mk = round(spend.get((m, region), 0.0), 2)
            churn_rate = round(churned / start_active, 4) if start_active else 0.0
            # Targets: planned off last year's run-rate with an ambitious uplift.
            target = round(revenue * (0.94 + 0.14 * rng.random()) / 1000) * 1000
            if region == "Europe" and m in {"2025-06", "2025-07", "2025-08", "2025-09"}:
                target = round(revenue * 1.15 / 1000) * 1000  # the miss after the price change
            rows.append((m, region, revenue, n_orders, round(revenue / n_orders, 2) if n_orders else 0.0,
                         new, churned, active_end, churn_rate, mk, round(mk / new, 2) if new else None, target))
            target_rows.append((m, region_ids[region], target))
    conn.executemany("INSERT INTO monthly_kpis VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    conn.executemany("INSERT INTO revenue_targets VALUES (?,?,?)", target_rows)


def ensure_database(db_path: Path | None = None) -> Path:
    settings = get_settings()
    return generate(db_path or settings.db_path, force=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the KPI warehouse")
    parser.add_argument("--db", type=Path, default=get_settings().db_path)
    parser.add_argument("--force", action="store_true", help="overwrite an existing database")
    args = parser.parse_args()
    path = generate(args.db, force=args.force)
    conn = sqlite3.connect(path)
    for table in ["regions", "products", "customers", "orders", "order_items", "marketing_spend", "monthly_kpis"]:
        print(f"{table:16s} {conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]:>8,} rows")
    conn.close()
    print(f"Database ready at {path}")


if __name__ == "__main__":
    main()
