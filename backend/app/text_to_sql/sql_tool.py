"""Safe execution of model-written SQL.

Defence in depth:
1. Static check (sqlglot): one statement, SELECT/WITH only, no DML/DDL anywhere,
   no dangerous functions.
2. Executed as hr_readonly: SELECT grants on HR tables only, read-only transactions.
3. SET LOCAL statement_timeout + a read-only transaction per query.
4. Wrapped in an outer LIMIT so a runaway query can't flood the UI or the model.
Errors come back as text with a hint, so the agent can fix its own query.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import psycopg
import sqlglot
from sqlglot import exp

from ..config import settings
from ..db import ro, rows_jsonable
from .schema import tables_hint

FORBIDDEN_FUNCS = {
    "pg_sleep", "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file",
    "lo_import", "lo_export", "lo_get", "dblink", "dblink_exec", "set_config",
    "pg_terminate_backend", "pg_cancel_backend", "pg_advisory_lock", "pg_notify",
    "query_to_xml", "pg_reload_conf", "current_setting",
}
WRITE_NODES = (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter,
               exp.Merge, exp.Command, exp.TruncateTable, exp.Grant)


class SQLRejected(ValueError):
    """The query failed the static safety check; the message goes back to the model."""
    pass


def clean_sql(sql: str) -> str:
    """Strip the ```sql fences and trailing semicolon that models often add."""
    sql = sql.strip()
    sql = re.sub(r"^```(?:sql)?\s*|\s*```$", "", sql, flags=re.I).strip()
    return sql.rstrip(";").strip()


def validate_sql(sql: str) -> str:
    """Static check before anything reaches the database.

    Raises SQLRejected unless the query is one SELECT/WITH statement with no
    write statements, forbidden functions or row locks.
    """
    sql = clean_sql(sql)
    if not sql:
        raise SQLRejected("Empty query.")
    if not re.match(r"^\s*(select|with)\b", sql, re.I):
        raise SQLRejected("Only SELECT queries are allowed (start with SELECT or WITH).")
    try:
        statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    except sqlglot.errors.ParseError:
        # sqlglot doesn't know every Postgres construct; the read-only role still
        # protects us. Just refuse obvious statement stacking.
        if ";" in sql:
            raise SQLRejected("Only one statement is allowed.")
        return sql
    if len(statements) != 1:
        raise SQLRejected("Only one statement is allowed.")
    tree = statements[0]
    if not isinstance(tree, (exp.Select, exp.Union, exp.Intersect, exp.Except, exp.Subquery)):
        raise SQLRejected("Only SELECT queries are allowed.")
    for node in tree.walk():
        if isinstance(node, WRITE_NODES):
            raise SQLRejected("Data-changing statements are not allowed.")
        if isinstance(node, (exp.Anonymous, exp.Func)):
            name = (node.name if isinstance(node, exp.Anonymous) else node.sql_name()).lower()
            if name in FORBIDDEN_FUNCS:
                raise SQLRejected(f"Function {name}() is not allowed.")
        if isinstance(node, exp.Lock):
            raise SQLRejected("Locking clauses are not allowed.")
    return sql


@dataclass
class SQLResult:
    """Outcome of one query (rows or an error), with separate views for model and UI."""
    sql: str
    columns: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    truncated: bool = False
    error: str | None = None
    hint: str | None = None

    def for_llm(self) -> dict:
        """What the model sees: at most SQL_ROWS_TO_LLM rows plus notes, or error + hint."""
        if self.error:
            return {"error": self.error, "hint": self.hint,
                    "next": "Fix the query and call run_sql again."}
        shown = self.rows[: settings.sql_rows_to_llm]
        out = {"row_count": len(self.rows), "columns": self.columns, "rows": shown}
        if self.truncated:
            out["note"] = f"Result cut at {settings.sql_row_limit} rows; add filters or aggregate."
        elif len(self.rows) > len(shown):
            out["note"] = f"Only the first {len(shown)} of {len(self.rows)} rows shown."
        if not self.rows:
            out["note"] = "No rows matched."
        return out

    def for_ui(self) -> dict:
        """What the UI shows: the SQL and every returned row (up to the row limit)."""
        return {"sql": self.sql, "columns": self.columns, "rows": self.rows,
                "truncated": self.truncated, "error": self.error}


def run_readonly_sql(sql: str, limit: int | None = None) -> SQLResult:
    """Validate the query, then run it as the read-only role.

    Runs in a read-only transaction with a statement timeout, wrapped in an
    outer LIMIT of limit + 1 rows (the extra row shows the result was cut).
    Database errors come back in SQLResult.error; nothing is raised.
    """
    limit = limit or settings.sql_row_limit
    try:
        sql = validate_sql(sql)
    except SQLRejected as e:
        return SQLResult(sql=clean_sql(sql), error=str(e),
                         hint="Write a single SELECT statement over the HR tables.")
    wrapped = f"SELECT * FROM (\n{sql}\n) AS _q LIMIT {limit + 1}"
    try:
        with ro().connection() as conn:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                conn.execute(f"SET LOCAL statement_timeout = {int(settings.sql_timeout_ms)}")
                cur = conn.execute(wrapped)
                cols = [c.name for c in cur.description or []]
                rows = cur.fetchall()
    except psycopg.errors.QueryCanceled:
        return SQLResult(sql=sql, error="Query took too long and was cancelled.",
                         hint="Filter by date range or employee, or aggregate.")
    except psycopg.errors.InsufficientPrivilege as e:
        return SQLResult(sql=sql, error=_first_line(e),
                         hint="Only HR tables can be queried. " + tables_hint(sql))
    except psycopg.Error as e:
        return SQLResult(sql=sql, error=_first_line(e), hint=tables_hint(sql))
    truncated = len(rows) > limit
    return SQLResult(sql=sql, columns=cols, rows=rows_jsonable(rows[:limit]), truncated=truncated)


def _first_line(e: Exception) -> str:
    """First line of a database error (the model doesn't need Postgres' detail lines)."""
    msg = str(e).strip()
    return msg.splitlines()[0] if msg else e.__class__.__name__
