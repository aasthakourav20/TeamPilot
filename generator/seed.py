"""One-time seed: org chart, balances, ~3 months of leave history and attendance."""

from __future__ import annotations

import datetime as dt
import logging
import random
import re

from common import (CFG, Calendar, d, ensure_year_balances, has_overlap, available_days,
                    insert_leave_request, leave_type_ids, now, pick_duration, pick_leave_type,
                    random_attendance, random_time, today)
from reference import (CEO, DEPARTMENTS, FIRST_NAMES_F, FIRST_NAMES_M, HOLIDAYS, LAST_NAMES,
                       LEAVE_REASONS, LEAVE_TYPES, LOCATIONS, SENIOR_PREFIX_PROB)

log = logging.getLogger("generator.seed")

HR_TABLES = ["pending_actions", "attendance", "leave_requests", "leave_balances",
             "holidays", "leave_types", "employees", "departments"]

REJECT_NOTES = [
    "Release week, please move this by a few days.",
    "Two others from the team are already out then.",
    "Client demo scheduled that day. Can we reschedule?",
    "Not enough balance, please apply as LOP or shorten.",
]


def reset(conn) -> None:
    """Wipe all HR data and restart id counters at 1.

    Clears department heads first, then TRUNCATEs HR_TABLES. CASCADE also empties tables
    that reference them, including the backend's conversations (so chat history is lost).
    """
    conn.execute("UPDATE departments SET head_id = NULL")
    conn.execute(f"TRUNCATE {', '.join(HR_TABLES)} RESTART IDENTITY CASCADE")


def is_seeded(conn) -> bool:
    """True once any employee exists; main() uses this to decide whether to seed."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM employees)").fetchone()[0]


# --------------------------------------------------------------------------
# Org chart
# --------------------------------------------------------------------------
def _email(name: str) -> str:
    """Work email from a name, e.g. 'Rahul Sharma' -> 'rahul.sharma@teampilot.example'."""
    return re.sub(r"[^a-z.]", "", name.lower().replace(" ", ".")) + "@teampilot.example"


def _rand_date(rng, start: dt.date, end: dt.date) -> dt.date:
    """Random date between start and end, both inclusive."""
    return start + dt.timedelta(days=rng.randint(0, (end - start).days))


def build_org(conn, rng: random.Random) -> dict:
    """Insert the departments and employees from reference.py with a reporting chain:
    CEO -> department heads -> team leads -> members.

    Named "anchor" people are always created; other members get random unique names.
    Returns {full name: employee id}.
    """
    anchors = {CEO[0]} | {dep["head"][0] for dep in DEPARTMENTS}
    for dep in DEPARTMENTS:
        for lead, _, _, members in dep["teams"]:
            if lead:
                anchors.add(lead[0])
            anchors.update(m[0] for m in members)
    used_names = set(anchors)

    def new_person() -> tuple[str, str]:
        """Random (name, gender) not used yet, so every employee name is unique."""
        while True:
            g = rng.choice("FM")
            first = rng.choice(FIRST_NAMES_F if g == "F" else FIRST_NAMES_M)
            name = f"{first} {rng.choice(LAST_NAMES)}"
            if name not in used_names:
                used_names.add(name)
                return name, g

    dept_ids = {}
    for dep in DEPARTMENTS:
        dept_ids[dep["code"]] = conn.execute(
            "INSERT INTO departments (code, name) VALUES (%s, %s) RETURNING id",
            (dep["code"], dep["name"])).fetchone()[0]

    counter = [0]
    max_hire = today() - dt.timedelta(days=30)

    def add(name, gender, title, dept_code, manager_id, hire_from, hire_to=None, hire=None):
        """Insert one employee and return their id.

        Gives the next TP0001-style code, a location (Engineering leans to Bengaluru) and a
        hire date: `hire` if given, else random in [hire_from, hire_to], never later than 30 days ago.
        """
        counter[0] += 1
        loc = "Bengaluru" if dept_code == "ENG" and rng.random() < 0.6 else rng.choice(LOCATIONS)
        hire = hire or _rand_date(rng, hire_from, min(hire_to or max_hire, max_hire))
        return conn.execute(
            """INSERT INTO employees (emp_code, full_name, email, gender, job_title,
                   department_id, manager_id, hire_date, location)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (f"TP{counter[0]:04d}", name, _email(name), gender, title,
             dept_ids[dept_code], manager_id, hire, loc)).fetchone()[0]

    fixed_hire = {"Rahul Sharma": dt.date(2019, 7, 15), "Priya Nair": dt.date(2022, 2, 1)}

    ceo_id = add(CEO[0], CEO[1], CEO[2], CEO[3], None, None, hire=dt.date(2016, 4, 1))
    people = {CEO[0]: ceo_id}
    for dep in DEPARTMENTS:
        code = dep["code"]
        hname, hg, htitle = dep["head"]
        head_id = add(hname, hg, htitle, code, ceo_id, dt.date(2016, 6, 1), dt.date(2020, 12, 31))
        people[hname] = head_id
        conn.execute("UPDATE departments SET head_id = %s WHERE id = %s", (head_id, dept_ids[code]))
        for lead, member_title, count, members in dep["teams"]:
            boss = head_id
            if lead:
                boss = add(lead[0], lead[1], lead[2], code, head_id,
                           dt.date(2017, 1, 1), dt.date(2022, 12, 31))
                people[lead[0]] = boss
            for mname, mg, mtitle in members:
                people[mname] = add(mname, mg, mtitle, code, boss, None, hire=fixed_hire.get(mname))
            for _ in range(count - len(members)):
                name, g = new_person()
                title = member_title
                if rng.random() < SENIOR_PREFIX_PROB:
                    title = f"Senior {member_title}"
                people[name] = add(name, g, title, code, boss, dt.date(2018, 1, 1))

    total = conn.execute("SELECT count(*) FROM employees").fetchone()[0]
    log.info("created %d employees in %d departments", total, len(DEPARTMENTS))
    return people


# --------------------------------------------------------------------------
# Balances
# --------------------------------------------------------------------------
def seed_opening_balances(conn, rng, hist_start: dt.date) -> None:
    """Pretend leave was taken Jan 1 .. hist_start so balances look lived-in."""
    year = today().year
    ensure_year_balances(conn, year)
    jan1 = dt.date(year, 1, 1)
    rows = conn.execute(
        """SELECT b.employee_id, b.leave_type_id, lt.code, b.allotted, e.hire_date
           FROM leave_balances b JOIN leave_types lt ON lt.id = b.leave_type_id
           JOIN employees e ON e.id = b.employee_id
           WHERE b.year = %s AND lt.code IN ('CL', 'SL', 'EL')""", (year,)).fetchall()
    for emp_id, type_id, code, allotted, hire in rows:
        frm = max(jan1, hire)
        frac = max(0, (hist_start - frm).days) / 365
        share = {"CL": (0.4, 1.0), "SL": (0.1, 0.8), "EL": (0.2, 0.9)}[code]
        used = round(float(allotted) * min(1, frac * 1.3) * rng.uniform(*share) * 2) / 2
        # No previous-year rows exist, so invent EL carried over from last year.
        carried = rng.choice([0, 0, 2, 4, 5.5, 8, 10, 12, 15]) if code == "EL" and hire < jan1 else 0
        conn.execute(
            """UPDATE leave_balances SET used = %s, carried_forward = %s
               WHERE employee_id = %s AND leave_type_id = %s AND year = %s""",
            (d(used), d(carried), emp_id, type_id, year))


# --------------------------------------------------------------------------
# Leave history
# --------------------------------------------------------------------------
def _at(day: dt.date, rng, hour_from=9, hour_to=19) -> dt.datetime:
    """A datetime on `day` at a random minute from hour_from:00 up to (not including) hour_to:00."""
    return dt.datetime.combine(day, dt.time(rng.randint(hour_from, hour_to - 1), rng.randint(0, 59)),
                               tzinfo=now().tzinfo)


def seed_scenarios(conn, cal: Calendar, people: dict, types: dict) -> None:
    """Fixed, reproducible demo cases referenced in the README."""
    t = today()
    year = t.year
    karthik = people["Karthik Reddy"]

    # Rahul: 4 CL left, asks for 6 consecutive CL days (breaks both balance and the 3-day rule).
    rahul = people["Rahul Sharma"]
    conn.execute(
        """UPDATE leave_balances SET used = allotted + carried_forward - 4
           WHERE employee_id = %s AND leave_type_id = %s AND year = %s""",
        (rahul, types["CL"], year))
    start = cal.next_working_day(t + dt.timedelta(days=(7 - t.weekday()) % 7 + 7))  # Monday after next
    end = cal.span_for(start, 6)
    ensure_year_balances(conn, start.year)
    insert_leave_request(
        conn, emp_id=rahul, approver_id=karthik, type_id=types["CL"], start=start, end=end,
        days=6, reason="Family wedding in Jaipur", status="pending",
        applied_at=now() - dt.timedelta(hours=5))

    # Priya: a clean 3-day EL request, well within balance -> "Approve Priya's leave".
    priya = people["Priya Nair"]
    start = cal.next_working_day(t + dt.timedelta(days=10))
    end = cal.span_for(start, 3)
    ensure_year_balances(conn, start.year)
    insert_leave_request(
        conn, emp_id=priya, approver_id=karthik, type_id=types["EL"], start=start, end=end,
        days=3, reason="Trip to hometown", status="pending",
        applied_at=now() - dt.timedelta(hours=26))


def seed_leave_history(conn, rng, cal: Calendar, hist_start: dt.date, types: dict,
                       skip: set[tuple[int, str]]) -> int:
    """Create 1-6 random leave requests per employee who has a manager.

    Start dates run from hist_start to about 5 weeks ahead (sick leave only up to today).
    Past requests are mostly approved; future ones are often still pending.
    (employee id, leave code) pairs in `skip` are never generated. Returns the count created.
    """
    t, n = today(), now()
    emps = conn.execute(
        "SELECT id, manager_id, gender, hire_date FROM employees WHERE manager_id IS NOT NULL"
    ).fetchall()
    created = 0
    for emp_id, mgr_id, gender, hire in emps:
        wanted = rng.choices([1, 2, 3, 4, 5, 6], weights=[8, 18, 26, 24, 15, 9])[0]
        tries = 0
        made = 0
        while made < wanted and tries < wanted * 4:
            tries += 1
            code = pick_leave_type(rng)
            if (emp_id, code) in skip:
                continue
            window_end = t if code == "SL" else t + dt.timedelta(days=35)
            start = cal.next_working_day(_rand_date(rng, max(hist_start, hire), window_end))
            if start < hire:
                continue
            future = start >= t
            # Decide status first: policy-breaking durations only on pending requests.
            if not future:
                status = rng.choices(["approved", "rejected", "cancelled"], weights=[88, 8, 4])[0]
                if code == "SL":
                    applied = min(_at(start, rng, 7, 11) + dt.timedelta(days=rng.choice([0, 0, 1])), n)
                else:
                    applied = _at(start - dt.timedelta(days=rng.randint(1, 20)), rng)
            else:
                applied = n - dt.timedelta(hours=rng.uniform(1, 240))
                recent = (n - applied) < dt.timedelta(hours=48)
                if rng.random() < (0.8 if recent else 0.25):
                    status = "pending"
                else:
                    status = rng.choices(["approved", "rejected"], weights=[90, 10])[0]
            days = pick_duration(rng, code, allow_policy_breach=(status == "pending"))
            end = start if days == 0.5 else cal.span_for(start, int(days))
            if has_overlap(conn, emp_id, start, end):
                continue
            ensure_year_balances(conn, start.year)
            avail = available_days(conn, emp_id, types[code], start.year)
            if code != "LOP" and avail is None:
                continue
            if avail is not None and avail < d(days):
                if status != "pending" or rng.random() > 0.1:
                    continue
            decided = note = None
            if status in ("approved", "rejected"):
                decided = min(applied + dt.timedelta(hours=rng.uniform(1, 36)), n)
                if status == "rejected":
                    note = rng.choice(REJECT_NOTES)
            elif status == "cancelled":
                decided = min(applied + dt.timedelta(hours=rng.uniform(1, 48)), n)
                note = "Cancelled by employee"
            insert_leave_request(
                conn, emp_id=emp_id, approver_id=mgr_id, type_id=types[code], start=start,
                end=end, days=days, reason=rng.choice(LEAVE_REASONS[code]), status=status,
                applied_at=applied, decided_at=decided, decision_note=note)
            made += 1
            created += 1
    return created


# --------------------------------------------------------------------------
# Attendance history
# --------------------------------------------------------------------------
def seed_attendance(conn, rng, cal: Calendar, start: dt.date, end: dt.date) -> int:
    """Attendance for every working day in [start, end], honouring approved leave."""
    emps = conn.execute("SELECT id, hire_date FROM employees WHERE is_active").fetchall()
    leaves = conn.execute(
        """SELECT id, employee_id, start_date, end_date, days FROM leave_requests
           WHERE status = 'approved' AND end_date >= %s AND start_date <= %s""",
        (start, end)).fetchall()
    by_emp: dict[int, list] = {}
    for lid, emp, s, e, days in leaves:
        by_emp.setdefault(emp, []).append((lid, s, e, days))

    rows = []
    for day in cal.working_days(start, end):
        for emp_id, hire in emps:
            if hire > day:
                continue
            leave = next(((lid, days) for lid, s, e, days in by_emp.get(emp_id, [])
                          if s <= day <= e), None)
            if leave and leave[1] == d(0.5):
                rows.append((emp_id, day, "half_day", random_time(rng, dt.time(9, 15), 40),
                             random_time(rng, dt.time(13, 30), 30), leave[0]))
            elif leave:
                rows.append((emp_id, day, "on_leave", None, None, leave[0]))
            else:
                status, cin, cout = random_attendance(rng)
                rows.append((emp_id, day, status, cin, cout, None))
    with conn.cursor().copy(
            "COPY attendance (employee_id, date, status, check_in, check_out, leave_request_id) "
            "FROM STDIN") as cp:
        for r in rows:
            cp.write_row(r)
    return len(rows)


# --------------------------------------------------------------------------
def run_seed(conn) -> None:
    """Seed everything in one transaction: leave types, holidays, org chart, balances,
    demo scenarios, leave history, and attendance up to yesterday.

    Uses the fixed SEED, so the same start date always produces the same data.
    """
    rng = random.Random(CFG.seed)
    with conn.transaction():
        conn.cursor().executemany(
            """INSERT INTO leave_types (code, name, annual_quota, max_carry_forward,
                   max_consecutive_days, is_paid, description)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""", LEAVE_TYPES)
        conn.cursor().executemany("INSERT INTO holidays (date, name) VALUES (%s, %s)", HOLIDAYS)
        cal = Calendar(conn)
        types = leave_type_ids(conn)
        hist_start = today() - dt.timedelta(days=CFG.history_days)

        people = build_org(conn, rng)
        seed_opening_balances(conn, rng, hist_start)
        seed_scenarios(conn, cal, people, types)
        n_req = seed_leave_history(conn, rng, cal, hist_start, types,
                                   skip={(people["Rahul Sharma"], "CL")})
        n_att = seed_attendance(conn, rng, cal, hist_start, today() - dt.timedelta(days=1))
    pending = conn.execute("SELECT count(*) FROM leave_requests WHERE status='pending'").fetchone()[0]
    log.info("seeded %d leave requests (%d pending) and %d attendance rows since %s",
             n_req + 2, pending, n_att, hist_start)
