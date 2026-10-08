"""Load db/schema.sql into the database in DATABASE_URL, then prove the money rules hold.

    python -m db.apply              # create/refresh the tables (safe to run twice)
    python -m db.apply --selftest   # + try to break the rules inside a transaction, then roll back
    python -m db.apply --reset      # DEV ONLY: drop every table and rebuild (refused if any order exists)

The self-test writes fake rows, tries the things that must be refused (a second order for
the same payment, a second hold on the same car, editing the audit log), and rolls everything
back, so the database is left exactly as it was.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def must_fail(cur: psycopg.Cursor, label: str, sql: str, params: tuple = ()) -> None:
    """Run sql inside a savepoint; it MUST raise. Print what the database said."""
    try:
        with cur.connection.transaction():  # a savepoint: a failure here doesn't abort the rest
            cur.execute(sql, params)
    except psycopg.Error as exc:
        first_line = str(exc).splitlines()[0]
        print(f"  refused ✓  {label:<44} ({first_line[:70]})")
        return
    raise SystemExit(f"  ACCEPTED ✗ {label}: the database allowed something it must refuse")


def selftest(conn: psycopg.Connection) -> None:
    print("self-test (everything is rolled back):")
    v = "0" * 64
    with conn.transaction(force_rollback=True), conn.cursor() as cur:
        cur.execute("set search_path = pitcrew")
        cur.execute("insert into inventory_versions values (%s, 1, now())", (v,))
        cur.execute("""insert into cars (stock_no, vin, year, make, model, trim, body, drivetrain,
                       transmission, fuel, mileage, price_usd, exterior_color, seats, features,
                       inventory_version)
                       values ('CM-9999','TESTVIN0000000001',2022,'Honda','Civic','LX','Sedan','FWD',
                       'CVT','Gasoline',1,22990,'Red',5,'Bluetooth',%s)""", (v,))
        cur.execute("""insert into holds (hold_id, stock_no, stripe_session_id, visitor_id, build_id, expires_at)
                       values ('hld_aaaaaaaaaaaa','CM-9999','cs_test_A','visitor1','bld_x', now() + interval '30 min')""")
        cur.execute("""insert into orders (order_id, reservation_no, stripe_session_id, stock_no, deposit_usd, state)
                       values ('ord_aaaaaaaaaaaa','CM-R-00001','cs_test_A','CM-9999',250,'expired')""")
        cur.execute("""insert into audit (action, outcome, trace_id) values ('publish_post','refused', %s)""",
                    ("a" * 32,))

        must_fail(cur, "same Stripe session → second order",
                  """insert into orders (order_id, reservation_no, stripe_session_id, stock_no, deposit_usd)
                     values ('ord_bbbbbbbbbbbb','CM-R-00002','cs_test_A','CM-9999',250)""")
        must_fail(cur, "second active hold on the same car",
                  """insert into holds (hold_id, stock_no, stripe_session_id, visitor_id, build_id, expires_at)
                     values ('hld_bbbbbbbbbbbb','CM-9999','cs_test_B','visitor2','bld_x', now())""")
        must_fail(cur, "edit the audit log", "update audit set outcome = 'done'")
        must_fail(cur, "delete from the audit log", "delete from audit")
        must_fail(cur, "a car status that doesn't exist", "update cars set status = 'gone'")
        must_fail(cur, "a failed run with no reason",
                  "insert into runs (run_id, status) values ('run_aaaaaaaaaaaa', 'failed')")
        must_fail(cur, "an action marked done but not verified",
                  """insert into actions (action_id, idempotency_key, agent, action, status, verified, payload)
                     values ('act_aaaaaaaaaaaa','k1','web_builder','deploy_site','done', false, '{}')""")
        must_fail(cur, "an approval with no user",
                  """insert into actions (action_id, idempotency_key, agent, action, status, payload)
                     values ('act_bbbbbbbbbbbb','k2','marketer','publish_post','pending_approval', '{}');
                     insert into approvals (approval_id, action_id, decision, decided_at)
                     values ('apr_aaaaaaaaaaaa','act_bbbbbbbbbbbb','approve', now())""")
    print("self-test passed: every rule held, nothing was kept")


def main() -> None:
    url = os.getenv("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL is not set: put it in pitcrew/.env (see .env.example)")
    sql = (ROOT / "db" / "schema.sql").read_text()
    with psycopg.connect(url, autocommit=False) as conn:
        if "--reset" in sys.argv:
            exists = conn.execute("select to_regclass('pitcrew.orders')").fetchone()[0]
            if exists and conn.execute("select count(*) from pitcrew.orders").fetchone()[0]:
                sys.exit("refusing --reset: pitcrew.orders has rows (real money records)")
            conn.execute("drop schema if exists pitcrew cascade")
            print("reset: schema 'pitcrew' dropped")
        conn.execute(sql)
        conn.commit()
        tables = conn.execute(
            "select tablename from pg_tables where schemaname = 'pitcrew' order by 1").fetchall()
        print(f"schema applied: {len(tables)} tables in schema 'pitcrew':",
              ", ".join(t[0] for t in tables))
        if "--selftest" in sys.argv:
            selftest(conn)


if __name__ == "__main__":
    main()
