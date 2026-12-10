"""Live mode: every few seconds, add attendance and new leave activity."""

from __future__ import annotations

import datetime as dt
import logging
import random
import time

from common import (CFG, Calendar, d, ensure_year_balances, recompute_carry_forward, has_overlap, available_days,
                    insert_leave_request, leave_type_ids, notify, now, pick_duration,
                    pick_leave_type, random_attendance, random_time, today)
from reference import LEAVE_REASONS
from seed import seed_attendance

log = logging.getLogger("generator.live")

MORNING_START = dt.time(8, 30)   # first check-ins
MORNING_RAMP = dt.timedelta(hours=2)
EVENING_START = dt.time(17, 30)  # first check-outs
EVENING_RAMP = dt.timedelta(hours=2)


def _ramp(t: dt.datetime, start: dt.time, length: dt.timedelta) -> float:
    """How far `t` is through a window that starts at `start` and lasts `length`, from 0.0 to 1.0.

    Used to spread check-ins over the morning and check-outs over the evening.
    """
    begin = dt.datetime.combine(t.date(), start, tzinfo=t.tzinfo)
    return max(0.0, min(1.0, (t - begin) / length))


class LiveGenerator:
    """Simulates the working day in real time.

    Each tick adds a few check-ins or check-outs and sometimes creates or cancels a leave request.
    """
    def __init__(self, conn):
        """Keep the connection and load the holiday calendar and leave-type ids once.

        The random generator is unseeded, so live activity differs on every run.
        """
        self.conn = conn
        self.rng = random.Random()
        self.cal = Calendar(conn)
        self.types = leave_type_ids(conn)

    # ------------------------------------------------------------------ attendance
    def backfill_attendance(self) -> None:
        """Repair the last 14 days after downtime.

        Days with no rows at all get a full simulated day. Days the generator only
        partly saw are closed: whoever never checked in was absent (or on leave),
        whoever never checked out left at a normal time.
        """
        t = today()
        frm = t - dt.timedelta(days=14)
        counts = dict(self.conn.execute(
            "SELECT date, count(*) FROM attendance WHERE date >= %s AND date < %s GROUP BY 1",
            (frm, t)).fetchall())
        for day in self.cal.working_days(frm, t - dt.timedelta(days=1)):
            if day not in counts:
                n = seed_attendance(self.conn, self.rng, self.cal, day, day)
                log.info("backfilled %s: %d rows (generator was not running)", day, n)
                continue
            added = self.conn.execute(
                """INSERT INTO attendance (employee_id, date, status, leave_request_id)
                   SELECT e.id, %(d)s,
                          CASE WHEN lr.id IS NULL THEN 'absent' ELSE 'on_leave' END, lr.id
                   FROM employees e
                   LEFT JOIN leave_requests lr ON lr.employee_id = e.id AND lr.status = 'approved'
                        AND %(d)s BETWEEN lr.start_date AND lr.end_date
                   WHERE e.is_active AND e.hire_date <= %(d)s
                   ON CONFLICT DO NOTHING""", {"d": day}).rowcount
            if added:
                log.info("closed %s: %d people never checked in", day, added)
            for emp_id, in self.conn.execute(
                    """SELECT employee_id FROM attendance
                       WHERE date = %s AND status IN ('present','wfh') AND check_out IS NULL""",
                    (day,)).fetchall():
                self.conn.execute(
                    "UPDATE attendance SET check_out = %s WHERE employee_id = %s AND date = %s",
                    (random_time(self.rng, dt.time(18, 15), 70), emp_id, day))

    def step_today(self) -> None:
        """Move today's attendance forward to match the clock.

        Mornings add missing check-ins (people on approved leave get on_leave/half_day rows);
        evenings fill in check-outs. Each step does at most checkins_per_tick rows.
        Does nothing on weekends and holidays.
        """
        n, t = now(), today()
        if not self.cal.is_working_day(t):
            return
        # Check-ins ramp up through the morning.
        active = self.conn.execute(
            "SELECT count(*) FROM employees WHERE is_active AND hire_date <= %s", (t,)).fetchone()[0]
        have = self.conn.execute(
            "SELECT count(*) FROM attendance WHERE date = %s", (t,)).fetchone()[0]
        target = int(active * _ramp(n, MORNING_START, MORNING_RAMP))
        todo = min(target - have, CFG.checkins_per_tick)
        if todo > 0:
            missing = self.conn.execute(
                """SELECT e.id, lr.id, lr.days FROM employees e
                   LEFT JOIN attendance a ON a.employee_id = e.id AND a.date = %(t)s
                   LEFT JOIN leave_requests lr ON lr.employee_id = e.id AND lr.status = 'approved'
                        AND %(t)s BETWEEN lr.start_date AND lr.end_date
                   WHERE e.is_active AND e.hire_date <= %(t)s AND a.employee_id IS NULL
                   ORDER BY random() LIMIT %(k)s""", {"t": t, "k": todo}).fetchall()
            in_ramp = _ramp(n, MORNING_START, MORNING_RAMP) < 1
            for emp_id, leave_id, days in missing:
                # Live check-ins use the real clock; catching up later in the day uses a
                # plausible morning time instead of e.g. 15:40.
                clock = (n.time().replace(second=0, microsecond=0, tzinfo=None) if in_ramp
                         else random_time(self.rng, dt.time(9, 15), 50))
                if leave_id and days == d(0.5):
                    row = ("half_day", clock, None, leave_id)
                elif leave_id:
                    row = ("on_leave", None, None, leave_id)
                else:
                    status, _, _ = random_attendance(self.rng)
                    row = (status, clock if status != "absent" else None, None, None)
                self.conn.execute(
                    """INSERT INTO attendance (employee_id, date, status, check_in, check_out,
                           leave_request_id) VALUES (%s,%s,%s,%s,%s,%s)
                       ON CONFLICT DO NOTHING""", (emp_id, t, *row))
            notify(self.conn, "attendance", date=t, count=len(missing))
        # Check-outs ramp up through the evening.
        frac = _ramp(n, EVENING_START, EVENING_RAMP)
        if frac > 0:
            worked, open_rows = self.conn.execute(
                """SELECT count(*), array_agg(employee_id) FILTER (WHERE check_out IS NULL)
                   FROM attendance WHERE date = %s AND status IN ('present','wfh','half_day')""",
                (t,)).fetchone()
            open_rows = [(e,) for e in (open_rows or [])]
            # Close check-outs until the share that has left matches the evening ramp.
            k = min(int(worked * frac) - (worked - len(open_rows)), CFG.checkins_per_tick)
            for emp_id, in self.rng.sample(open_rows, max(0, min(k, len(open_rows)))):
                clock = (n.time().replace(second=0, microsecond=0, tzinfo=None) if frac < 1
                         else random_time(self.rng, dt.time(18, 15), 70))
                self.conn.execute(
                    "UPDATE attendance SET check_out = %s WHERE employee_id = %s AND date = %s",
                    (clock, emp_id, t))

    # ------------------------------------------------------------------ leave
    def new_leave_request(self) -> None:
        """Try to create one pending leave request for a random employee who has a manager.

        Gives up quietly if the dates overlap existing leave, there is no balance row, or
        (90% of the time) the balance is too small. On success sends 'leave_request_created'.
        """
        rng, t = self.rng, today()
        emp = self.conn.execute(
            """SELECT id, manager_id, full_name FROM employees
               WHERE is_active AND manager_id IS NOT NULL ORDER BY random() LIMIT 1""").fetchone()
        if not emp:
            return
        emp_id, mgr_id, name = emp
        code = pick_leave_type(rng)
        if code == "SL":
            start = self.cal.next_working_day(t)
        else:
            start = self.cal.next_working_day(t + dt.timedelta(days=rng.randint(2, 30)))
        days = pick_duration(rng, code, allow_policy_breach=True)
        end = start if days == 0.5 else self.cal.span_for(start, int(days))
        if has_overlap(self.conn, emp_id, start, end):
            return
        ensure_year_balances(self.conn, start.year)
        avail = available_days(self.conn, emp_id, self.types[code], start.year)
        if code != "LOP" and avail is None:
            return
        # Most people only ask for what they have; ~10% overreach so managers see it.
        if avail is not None and avail < d(days) and rng.random() > 0.1:
            return
        rid = insert_leave_request(
            self.conn, emp_id=emp_id, approver_id=mgr_id, type_id=self.types[code],
            start=start, end=end, days=days, reason=rng.choice(LEAVE_REASONS[code]),
            status="pending", applied_at=now())
        notify(self.conn, "leave_request_created", id=rid, employee_id=emp_id,
               approver_id=mgr_id, type=code, start=start, end=end, days=days)
        log.info("new %s request #%d: %s, %s..%s (%s days)", code, rid, name, start, end, days)

    def maybe_cancel(self) -> None:
        """Cancel one random pending request whose leave has not started, as if the employee withdrew it.

        Sends 'leave_request_cancelled' so the approver's UI can update.
        """
        row = self.conn.execute(
            """UPDATE leave_requests SET status = 'cancelled', decided_at = now(),
                   decision_note = 'Cancelled by employee'
               WHERE id = (SELECT id FROM leave_requests WHERE status = 'pending'
                           AND start_date > %s ORDER BY random() LIMIT 1)
               RETURNING id, approver_id""", (today(),)).fetchone()
        if row:
            notify(self.conn, "leave_request_cancelled", id=row[0], approver_id=row[1])
            log.info("request #%d cancelled by employee", row[0])

    def expire_stale(self) -> None:
        """Pending requests a week past their end date are closed automatically."""
        rows = self.conn.execute(
            """UPDATE leave_requests SET status = 'cancelled', decided_at = now(),
                   decision_note = 'Auto-cancelled: not actioned before the leave ended'
               WHERE status = 'pending' AND end_date < %s RETURNING id""",
            (today() - dt.timedelta(days=7),)).fetchall()
        if rows:
            log.info("auto-cancelled %d stale requests", len(rows))

    # ------------------------------------------------------------------ loop
    def tick(self) -> None:
        """One loop step in a single transaction: ensure this year's balances, update attendance,
        then maybe add or cancel a leave request.

        If anything fails the whole tick rolls back, and its pg_notify events are never sent.
        """
        with self.conn.transaction():
            ensure_year_balances(self.conn, today().year)
            self.step_today()
            if self.rng.random() < CFG.leave_request_prob:
                self.new_leave_request()
            if self.rng.random() < CFG.cancel_prob:
                self.maybe_cancel()

    def run(self) -> None:
        """Main loop; runs forever.

        Starts by repairing missed days and expiring stale requests, then ticks every
        tick_seconds. At midnight it closes yesterday; on a new year it also creates the new
        balances and settles carry-forward. A failed tick is logged, not fatal.
        """
        with self.conn.transaction():
            self.backfill_attendance()
            self.expire_stale()
        log.info("live mode: tick every %ss", CFG.tick_seconds)
        last_day = today()
        while True:
            try:
                if today() != last_day:          # midnight: close yesterday, housekeeping
                    with self.conn.transaction():
                        self.backfill_attendance()
                        self.expire_stale()
                        if today().year != last_day.year:
                            ensure_year_balances(self.conn, today().year)
                            recompute_carry_forward(self.conn, today().year)
                    last_day = today()
                self.tick()
            except Exception:
                log.exception("tick failed; continuing")
            time.sleep(CFG.tick_seconds)
