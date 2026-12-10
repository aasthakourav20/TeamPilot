"""Shared helpers: config, clock, working-day calendar, leave-request logic."""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import random
from dataclasses import dataclass
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg

log = logging.getLogger("generator")


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Config:
    """Generator settings, read from environment variables once at import time.

    Each field falls back to a local-development default when its variable is unset.
    """
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql://teampilot:teampilot@localhost:5432/teampilot")
    tz_name: str = os.getenv("TZ_NAME", "Asia/Kolkata")
    seed: int = int(os.getenv("SEED", "42"))
    history_days: int = int(os.getenv("HISTORY_DAYS", "90"))
    tick_seconds: float = float(os.getenv("TICK_SECONDS", "5"))
    # Chance per tick of a new leave request (0.05 at 5s ticks ≈ one every ~100s).
    leave_request_prob: float = float(os.getenv("LEAVE_REQUEST_PROB", "0.05"))
    cancel_prob: float = float(os.getenv("CANCEL_PROB", "0.005"))
    # Attendance check-ins per tick during the morning ramp.
    checkins_per_tick: int = int(os.getenv("CHECKINS_PER_TICK", "6"))


CFG = Config()
TZ = ZoneInfo(CFG.tz_name)


def now() -> dt.datetime:
    """Current time as a timezone-aware datetime in the company timezone (TZ_NAME)."""
    return dt.datetime.now(TZ)


def today() -> dt.date:
    """Today's date in the company timezone, so the day rolls over at local midnight, not UTC."""
    return now().date()


def d(x) -> Decimal:
    """Convert a number to Decimal via str, so 0.5 stays exactly 0.5 when compared with NUMERIC columns."""
    return Decimal(str(x))


# --------------------------------------------------------------------------
# Working-day calendar
# --------------------------------------------------------------------------
class Calendar:
    """Working days: Monday to Friday, minus company holidays.

    Holiday dates are loaded once from the holidays table when the object is created.
    """
    def __init__(self, conn: psycopg.Connection):
        """Load every holiday date into a set for fast lookups."""
        self.holidays = {r[0] for r in conn.execute("SELECT date FROM holidays")}

    def is_working_day(self, day: dt.date) -> bool:
        """True for a Monday-Friday date that is not a holiday."""
        return day.weekday() < 5 and day not in self.holidays

    def next_working_day(self, day: dt.date) -> dt.date:
        """Return `day` if it is a working day, otherwise the first working day after it."""
        while not self.is_working_day(day):
            day += dt.timedelta(days=1)
        return day

    def span_for(self, start: dt.date, n_days: int) -> dt.date:
        """End date such that [start, end] holds n_days working days."""
        day, counted = start, 0
        while True:
            if self.is_working_day(day):
                counted += 1
                if counted == n_days:
                    return day
            day += dt.timedelta(days=1)

    def working_days(self, start: dt.date, end: dt.date) -> list[dt.date]:
        """All working days from start to end, both inclusive, in date order."""
        out, day = [], start
        while day <= end:
            if self.is_working_day(day):
                out.append(day)
            day += dt.timedelta(days=1)
        return out


# --------------------------------------------------------------------------
# Leave helpers
# Leave codes: CL casual, SL sick, EL earned, ML maternity, PL paternity, and
# LOP "loss of pay" = Leave Without Pay (no yearly quota, so it has no balance row).
# Carry-forward: unused leave moved into the next year, capped per type by
# leave_types.max_carry_forward (only EL allows it).
# --------------------------------------------------------------------------
def leave_type_ids(conn) -> dict[str, int]:
    """Map each leave-type code (e.g. 'CL') to its database id."""
    return {code: i for i, code in conn.execute("SELECT id, code FROM leave_types")}


def has_overlap(conn, emp_id: int, start: dt.date, end: dt.date) -> bool:
    """True if the employee already has pending or approved leave touching [start, end].

    Used so the generator never books the same day off twice.
    """
    row = conn.execute(
        """SELECT 1 FROM leave_requests
           WHERE employee_id = %s AND status IN ('pending', 'approved')
             AND start_date <= %s AND end_date >= %s LIMIT 1""",
        (emp_id, end, start)).fetchone()
    return row is not None


def available_days(conn, emp_id: int, type_id: int, year: int) -> Decimal | None:
    """allotted + carried - used - pending. None if no balance row (e.g. LOP)."""
    row = conn.execute(
        """SELECT available FROM leave_balance_summary
           WHERE employee_id = %s AND year = %s
             AND leave_type_code = (SELECT code FROM leave_types WHERE id = %s)""",
        (emp_id, year, type_id)).fetchone()
    return row[0] if row else None


def ensure_year_balances(conn, year: int) -> None:
    """Create balance rows for `year` if missing (new joiners, new year). Idempotent."""
    conn.execute(
        """
        INSERT INTO leave_balances (employee_id, leave_type_id, year, allotted, carried_forward, used)
        SELECT e.id, lt.id, %(y)s,
               -- pro-rate for people who joined during the year, round to 0.5
               CASE WHEN e.hire_date > make_date(%(y)s, 1, 1)
                    THEN round(lt.annual_quota * (13 - EXTRACT(MONTH FROM e.hire_date)) / 12 * 2) / 2
                    ELSE lt.annual_quota END,
               -- carry forward unused EL from the previous year, capped
               COALESCE(LEAST(lt.max_carry_forward,
                    GREATEST(prev.allotted + prev.carried_forward - prev.used, 0)), 0),
               0
        FROM employees e
        CROSS JOIN leave_types lt
        LEFT JOIN leave_balances prev
               ON prev.employee_id = e.id AND prev.leave_type_id = lt.id AND prev.year = %(y)s - 1
        WHERE e.is_active
          AND lt.annual_quota IS NOT NULL
          AND (lt.code <> 'ML' OR e.gender = 'F')
          AND (lt.code <> 'PL' OR e.gender = 'M')
          AND e.hire_date <= make_date(%(y)s, 12, 31)
        ON CONFLICT DO NOTHING
        """,
        {"y": year})


def recompute_carry_forward(conn, year: int) -> None:
    """On Jan 1, settle carry-forward from the year that just closed."""
    conn.execute(
        """
        UPDATE leave_balances b
        SET carried_forward = LEAST(lt.max_carry_forward,
                GREATEST(prev.allotted + prev.carried_forward - prev.used, 0))
        FROM leave_types lt, leave_balances prev
        WHERE lt.id = b.leave_type_id AND b.year = %(y)s
          AND prev.employee_id = b.employee_id AND prev.leave_type_id = b.leave_type_id
          AND prev.year = %(y)s - 1
        """, {"y": year})


def pick_leave_type(rng: random.Random) -> str:
    """Pick a random leave-type code, weighted CL 45, EL 27, SL 25, LOP 3 (out of 100)."""
    return rng.choices(["CL", "SL", "EL", "LOP"], weights=[45, 25, 27, 3])[0]


def pick_duration(rng: random.Random, code: str, allow_policy_breach: bool) -> float:
    """Pick a leave length in working days for leave type `code` (0.5 means a half day).

    With allow_policy_breach, about 6% of CL requests get 4-6 days, which breaks the
    3-day CL limit on purpose so approvers have violations to catch.
    """
    if code == "CL":
        if allow_policy_breach and rng.random() < 0.06:
            return rng.choice([4, 5, 6])           # breaks the 3-day CL rule on purpose
        if rng.random() < 0.12:
            return 0.5
        return rng.choices([1, 2, 3], weights=[55, 30, 15])[0]
    if code == "SL":
        return rng.choices([1, 2, 3, 4], weights=[50, 30, 13, 7])[0]
    if code == "EL":
        return rng.choices([2, 3, 4, 5, 7, 10], weights=[15, 20, 20, 25, 12, 8])[0]
    return rng.choice([1, 2, 3, 5])                # LOP


def insert_leave_request(conn, *, emp_id, approver_id, type_id, start, end, days, reason,
                         status, applied_at, decided_at=None, decision_note=None) -> int:
    """Insert one leave request and return its new id.

    If it is inserted already approved, its days are also added to the employee's
    `used` balance for the year of the start date.
    """
    rid = conn.execute(
        """INSERT INTO leave_requests
             (employee_id, leave_type_id, start_date, end_date, days, reason, status,
              approver_id, applied_at, decided_at, decision_note)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
        (emp_id, type_id, start, end, d(days), reason, status, approver_id,
         applied_at, decided_at, decision_note)).fetchone()[0]
    if status == "approved":
        conn.execute(
            """UPDATE leave_balances SET used = used + %s
               WHERE employee_id = %s AND leave_type_id = %s AND year = %s""",
            (d(days), emp_id, type_id, start.year))
    return rid


def notify(conn, event: str, **payload) -> None:
    """Send an event on the Postgres 'hr_events' channel with pg_notify.

    The payload is JSON {"event": event, **payload}; dates become strings. The backend
    LISTENs on this channel and forwards events to the UI. Postgres delivers a
    notification only when the surrounding transaction commits.
    """
    conn.execute("SELECT pg_notify('hr_events', %s)",
                 (json.dumps({"event": event, **payload}, default=str),))


def random_time(rng: random.Random, center: dt.time, spread_min: int) -> dt.time:
    """Random clock time near `center` (bell-shaped), never more than spread_min minutes away.

    Seconds are dropped so times look like real punch-clock entries.
    """
    base = dt.datetime.combine(dt.date(2000, 1, 1), center)
    t = base + dt.timedelta(minutes=rng.gauss(0, spread_min / 2))
    t = max(base - dt.timedelta(minutes=spread_min), min(base + dt.timedelta(minutes=spread_min), t))
    return t.time().replace(second=0, microsecond=0)


def random_attendance(rng: random.Random) -> tuple[str, dt.time | None, dt.time | None]:
    """Status + times for a normal (non-leave) working day."""
    status = rng.choices(["present", "wfh", "absent"], weights=[81, 17, 2])[0]
    if status == "absent":
        return status, None, None
    return (status,
            random_time(rng, dt.time(9, 15), 50),
            random_time(rng, dt.time(18, 15), 70))
