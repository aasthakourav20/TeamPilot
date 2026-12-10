"""TeamPilot HR data generator.

    python main.py            # seed if the DB is empty, then run live
    python main.py --reset    # wipe HR tables, re-seed, then run live
    python main.py --seed-only
"""

import argparse
import logging
import time

import psycopg

from common import CFG
from live import LiveGenerator
from seed import is_seeded, reset, run_seed

LOCK_ID = 727001  # advisory lock: only one generator writes at a time


def connect(retries: int = 30) -> psycopg.Connection:
    """Open an autocommit connection to Postgres, retrying every 2 seconds up to `retries` times.

    The database may still be starting up when the generator launches.
    """
    for attempt in range(retries):
        try:
            return psycopg.connect(CFG.database_url, autocommit=True)
        except psycopg.OperationalError as e:
            logging.warning("database not ready (%s), retrying...", str(e).strip().splitlines()[0])
            time.sleep(2)
    raise SystemExit("could not connect to the database")


def main() -> None:
    """Command-line entry point: lock, optionally reset, seed if empty, then run live mode.

    The Postgres advisory lock (an app-defined lock on the number LOCK_ID) is held for
    the life of this connection, so a second generator exits instead of writing too.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="wipe HR tables and re-seed")
    ap.add_argument("--seed-only", action="store_true", help="seed and exit")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    conn = connect()
    if not conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_ID,)).fetchone()[0]:
        raise SystemExit("another generator is already running")

    if args.reset:
        logging.info("resetting HR tables")
        with conn.transaction():
            reset(conn)
    if not is_seeded(conn):
        logging.info("seeding (seed=%d, history=%d days)", CFG.seed, CFG.history_days)
        run_seed(conn)
    else:
        logging.info("database already seeded; skipping seed")

    if not args.seed_only:
        LiveGenerator(conn).run()


if __name__ == "__main__":
    main()
