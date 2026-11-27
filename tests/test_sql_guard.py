import sqlite3

import pytest

from app.db import QueryError
from app.sql_guard import UnsafeSQLError, validate_sql


@pytest.mark.parametrize("sql", [
    "SELECT 1",
    "select * from monthly_kpis;",
    "WITH x AS (SELECT 1 AS a) SELECT a FROM x",
    "SELECT 'drop table x; delete' AS note",            # keywords inside strings are fine
    "SELECT replace(region, 'a', 'b') FROM monthly_kpis",  # replace() the function is fine
    "-- comment\nSELECT month FROM monthly_kpis /* inline */",
])
def test_allows_read_only(sql):
    assert validate_sql(sql)


@pytest.mark.parametrize("sql", [
    "",
    "DROP TABLE orders",
    "DELETE FROM orders",
    "UPDATE orders SET status = 'x'",
    "INSERT INTO regions VALUES (9, 'x', 'y')",
    "SELECT 1; DROP TABLE orders",
    "SELECT 1; SELECT 2",
    "PRAGMA table_info(orders)",
    "ATTACH DATABASE 'x.db' AS x",
    "WITH x AS (DELETE FROM orders RETURNING *) SELECT * FROM x",
    "SELECT * FROM orders WHERE 'unterminated",
    "CREATE TABLE t(a)",
])
def test_rejects_unsafe(sql):
    with pytest.raises(UnsafeSQLError):
        validate_sql(sql)


def test_warehouse_reports_errors_and_blocks_writes(warehouse):
    with pytest.raises(QueryError, match="Only read-only"):
        warehouse.query("DELETE FROM orders")
    with pytest.raises(QueryError, match="no such column"):
        warehouse.query("SELECT nope FROM orders")


def test_connection_is_read_only_even_without_validator(warehouse):
    conn = warehouse._connect()
    with pytest.raises(sqlite3.DatabaseError):
        conn.execute("DELETE FROM orders")
    conn.close()


def test_query_timeout(warehouse):
    from app.db import Warehouse
    slow = Warehouse(warehouse.db_path, timeout_seconds=0.05)
    with pytest.raises(QueryError, match="time limit"):
        slow.query("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) SELECT COUNT(*) FROM c")


def test_row_cap(warehouse):
    from app.db import Warehouse
    capped = Warehouse(warehouse.db_path, max_rows=10)
    res = capped.query("SELECT * FROM orders")
    assert res.row_count == 10 and res.truncated
