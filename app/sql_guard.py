"""Static validation for agent-generated SQL.

This is the first of three layers of protection (see app/db.py for the others):
  1. this validator rejects anything that is not a single read-only SELECT/WITH query,
  2. the connection is opened with SQLite's read-only URI mode,
  3. an SQLite authorizer denies every action except reads and function calls.
"""

from __future__ import annotations

import re

FORBIDDEN_KEYWORDS = {
    "insert", "update", "delete", "drop", "alter", "create", "attach", "detach",
    "pragma", "vacuum", "reindex", "truncate", "grant", "revoke", "begin", "commit", "rollback",
    "savepoint", "release", "analyze", "load_extension",
}


class UnsafeSQLError(ValueError):
    """Raised when a query is not a single read-only statement."""


def _strip_literals_and_comments(sql: str) -> str:
    """Blank out string literals, quoted identifiers and comments so keyword checks
    don't trip on values like WHERE note = 'drop shipping'."""
    out, i, n = [], 0, len(sql)
    while i < n:
        ch = sql[i]
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j == -1 else j
            out.append(" ")
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j == -1:
                raise UnsafeSQLError("Unterminated block comment.")
            i = j + 2
            out.append(" ")
        elif ch in ("'", '"', "`", "["):
            close = "]" if ch == "[" else ch
            j = i + 1
            while j < n:
                if sql[j] == close:
                    if close != "]" and j + 1 < n and sql[j + 1] == close:  # escaped quote
                        j += 2
                        continue
                    break
                j += 1
            if j >= n:
                raise UnsafeSQLError("Unterminated quoted string or identifier.")
            out.append(" '' " if ch == "'" else " _ident_ ")
            i = j + 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def validate_sql(sql: str) -> str:
    """Return a normalized query if it is safe to run, else raise UnsafeSQLError."""
    if not sql or not sql.strip():
        raise UnsafeSQLError("Query is empty.")
    cleaned = _strip_literals_and_comments(sql)
    statements = [s for s in cleaned.split(";") if s.strip()]
    if len(statements) != 1:
        raise UnsafeSQLError("Exactly one SQL statement is allowed.")
    body = statements[0].strip().lower()
    first = re.match(r"[a-z]+", body)
    if not first or first.group(0) not in {"select", "with"}:
        raise UnsafeSQLError("Only read-only SELECT (or WITH ... SELECT) queries are allowed.")
    words = set(re.findall(r"[a-z_]+", body))
    bad = sorted(words & FORBIDDEN_KEYWORDS)
    if bad:
        raise UnsafeSQLError(f"Forbidden keyword(s) in query: {', '.join(bad)}.")
    # Return the original text minus a trailing semicolon and surrounding whitespace.
    return sql.strip().rstrip(";").strip()
