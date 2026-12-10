"""Connection pools and JSON-friendly row conversion."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import settings

_rw: ConnectionPool | None = None
_ro: ConnectionPool | None = None


def open_pools() -> bool:
    """Open both pools. Returns False if they were already open."""
    global _rw, _ro
    if _rw is not None and not _rw.closed:
        return False
    _rw = ConnectionPool(settings.database_url, min_size=1, max_size=8,
                         kwargs={"row_factory": dict_row}, open=True)
    _ro = ConnectionPool(settings.readonly_database_url, min_size=1, max_size=8,
                         kwargs={"row_factory": dict_row}, open=True)
    return True


def close_pools() -> None:
    """Close both pools (at shutdown) and forget them."""
    global _rw, _ro
    for p in (_rw, _ro):
        if p:
            p.close()
    _rw = _ro = None


def rw() -> ConnectionPool:
    """Owner connection. Only application code (approvals, documents) uses this."""
    assert _rw, "pools not opened"
    return _rw


def ro() -> ConnectionPool:
    """Read-only connection for LLM-written SQL."""
    assert _ro, "pools not opened"
    return _ro


def jsonable(v):
    """Make database values JSON-safe: Decimal -> int/float, dates and times -> ISO
    strings, timedelta -> text; lists and dicts are converted recursively.
    """
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    if isinstance(v, dt.timedelta):
        return str(v)
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    if isinstance(v, dict):
        return {k: jsonable(x) for k, x in v.items()}
    return v


def rows_jsonable(rows: list[dict]) -> list[dict]:
    """jsonable() for a list of row dicts."""
    return [{k: jsonable(v) for k, v in r.items()} for r in rows]
