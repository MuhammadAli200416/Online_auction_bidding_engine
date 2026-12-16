"""Crash-recovery test: kill PostgreSQL in the middle of auction closing, restart, check.

    python lab/crash_test.py --pgdata "C:\\Program Files\\PostgreSQL\\16\\data"
    python lab/crash_test.py --stop-cmd "..." --start-cmd "..."     # custom stop/start
    python lab/crash_test.py --async-commit ...                     # see what synchronous_commit=off risks

WARNING: this stops the WHOLE PostgreSQL server with an immediate shutdown
(like pulling the power cord), so every open session on every database is
cut off. Committed data is safe (that is the point of the test), but do not
run it while someone else is using the server.

CONCEPT: WRITE-AHEAD LOG (WAL). PostgreSQL never changes a data page on
disk first. It writes a description of the change to the WAL, and at COMMIT
it flushes the WAL to disk (fsync) before it tells the client "committed".
The changed data pages may stay in memory for minutes. After a crash the
server replays the WAL from the last checkpoint (REDO), so every
acknowledged commit comes back. Changes of transactions that never
committed are replayed too, but their transaction id is not marked
committed, so MVCC treats those row versions as invisible: PostgreSQL needs
no UNDO pass.

What one run does:
  1. Setup: fresh users, CLOSE auctions with bids whose deadline has passed,
     1 STUCK auction, and a few OPEN auctions.
  2. Starts three workers:
       closer  closes the CLOSE auctions one by one (autocommit) and records
               every close the server acknowledged
       stuck   BEGIN; close_auction(STUCK); then waits without committing,
               so a close is guaranteed to be half done at crash time
       bidder  keeps bidding on the OPEN auctions and records accepted bids
  3. When about half of the closes are acknowledged: immediate shutdown.
  4. Restarts the server and waits until it accepts connections.
  5. Checks:
       durability   every acknowledged close and bid is still there
       atomicity    the STUCK auction is fully open again (no half close);
                    the close that was in flight is all-or-nothing
       invariants   auction_pkg.check_invariants() returns no rows
       money        total balance is unchanged; held_amount = sum of holds
       audit        one 'closed' audit row per closed auction
       still works  the remaining auctions close normally after recovery
  6. Writes docs/results/crash_recovery.md and .json (with --report).

Exit code 0 only if every check passed.
"""

import argparse
import json
import os
import random
import shlex
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ROOT / "docs" / "results"


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "dbname=auction_test"),
                   help="database to use (default: DATABASE_URL or auction_test)")
    p.add_argument("--pgdata", help="data directory, used to build the default pg_ctl stop/start commands")
    p.add_argument("--pg-ctl", default="pg_ctl", help="path to pg_ctl")
    p.add_argument("--stop-cmd", help="shell command that crashes the server (default: pg_ctl stop -m immediate)")
    p.add_argument("--start-cmd", help="shell command that starts it again (default: pg_ctl start)")
    p.add_argument("--auctions", type=int, default=60, help="auctions waiting to be closed")
    p.add_argument("--crash-after", type=float, default=0.5,
                   help="crash once this fraction of the closes is acknowledged")
    p.add_argument("--pause", type=float, default=0.03, help="seconds between two closes")
    p.add_argument("--async-commit", action="store_true",
                   help="closer uses synchronous_commit=off: acknowledged closes MAY be lost (reported, not failed)")
    p.add_argument("--restart-timeout", type=float, default=120)
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--report", action="store_true", help="write docs/results/crash_recovery.md and .json")
    a = p.parse_args()
    if not (a.pgdata or (a.stop_cmd and a.start_cmd)):
        p.error("give --pgdata, or both --stop-cmd and --start-cmd (this test restarts the server)")
    return a


def commands(a):
    if a.stop_cmd:
        stop = a.stop_cmd
    else:
        stop = [a.pg_ctl, "-D", a.pgdata, "stop", "-m", "immediate"]
    if a.start_cmd:
        start = a.start_cmd
    else:
        start = [a.pg_ctl, "-D", a.pgdata, "-l", str(Path(a.pgdata) / "crash_test_restart.log"), "start", "-w"]
    return stop, start


def shell(cmd):
    p = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


# ---------------------------------------------------------------- setup

def setup(dsn, n_close, rnd):
    tag = f"crash{int(time.time())}"
    with psycopg.connect(dsn, autocommit=True) as c:
        q = lambda sql, *args: c.execute(sql, args).fetchone()[0]  # noqa: E731
        category = q("SELECT id FROM categories ORDER BY id LIMIT 1")
        seller = q("SELECT auction_pkg.create_user(%s, %s, 'seller', 0)", f"{tag} seller", f"{tag}-s@lab.test")
        # the STUCK close keeps its wallets locked until the crash, so it gets
        # its own seller and bidder: nobody else waits on those locks
        seller2 = q("SELECT auction_pkg.create_user(%s, %s, 'seller', 0)", f"{tag} seller2", f"{tag}-s2@lab.test")
        bidders = [q("SELECT auction_pkg.create_user(%s, %s, 'bidder', 1000000)",
                     f"{tag} bidder {i}", f"{tag}-b{i}@lab.test") for i in range(6)]
        stuck_bidder = q("SELECT auction_pkg.create_user(%s, %s, 'bidder', 1000000)",
                         f"{tag} bidder stuck", f"{tag}-bx@lab.test")

        def auction(owner, title, ends_in, window="0 seconds"):
            # snipe_window 0: the setup bids must not extend the deadline
            return q("SELECT auction_pkg.create_auction(%s, %s, 'collectible', %s, 1000, 10, "
                     "clock_timestamp() + %s::interval, NULL, '{}'::jsonb, NULL, %s::interval)",
                     owner, category, title, ends_in, window)

        close_ids = [auction(seller, f"{tag} lot {i}", "4 seconds") for i in range(n_close)]
        stuck_id = auction(seller2, f"{tag} stuck lot", "4 seconds")
        open_ids = [auction(seller, f"{tag} open lot {i}", "1 hour", "10 seconds") for i in range(3)]

        for aid in close_ids:
            price = 1000
            for _ in range(rnd.randint(0, 3)):   # some auctions end with no bids
                r = c.execute("SELECT (r).status FROM auction_pkg.place_bid(%s, %s, %s) r",
                              (aid, rnd.choice(bidders), price)).fetchone()[0]
                if r == "accepted":
                    price += 10 * rnd.randint(1, 5)
        c.execute("SELECT auction_pkg.place_bid(%s, %s, 1500)", (stuck_id, stuck_bidder))
    # wait for the deadlines to pass
    time.sleep(4.5)
    return dict(tag=tag, seller=seller, seller2=seller2, bidders=bidders, stuck_bidder=stuck_bidder,
                close_ids=close_ids, stuck_id=stuck_id, open_ids=open_ids)


def snapshot(dsn, s):
    users = [s["seller"], s["seller2"], s["stuck_bidder"]] + s["bidders"]
    with psycopg.connect(dsn) as c:
        total, held = c.execute("SELECT sum(balance), sum(held_amount) FROM wallets WHERE user_id = ANY(%s)",
                                (users,)).fetchone()
        stuck = c.execute("SELECT current_high_bid, current_high_bidder FROM auctions WHERE id = %s",
                          (s["stuck_id"],)).fetchone()
        started = c.execute("SELECT pg_postmaster_start_time()").fetchone()[0]
        # violations left by earlier runs (e.g. naive lab runs) are not this test's doing
        old = c.execute("SELECT count(*) FROM auction_pkg.check_invariants()").fetchone()[0]
    return dict(total=total, held=held, stuck_high=stuck[0], stuck_leader=stuck[1], started=started,
                old_violations=old)


# ---------------------------------------------------------------- workers

class Closer(threading.Thread):
    def __init__(self, dsn, ids, pause, async_commit):
        super().__init__(daemon=True)
        self.dsn, self.ids, self.pause, self.async_commit = dsn, ids, pause, async_commit
        self.acked = {}          # auction id -> status the server acknowledged
        self.in_flight = None    # the close that was running when the server died
        self.error = None

    def run(self):
        try:
            with psycopg.connect(self.dsn, autocommit=True) as c:
                if self.async_commit:
                    c.execute("SET synchronous_commit = off")
                for aid in self.ids:
                    self.in_flight = aid
                    st = c.execute("SELECT (r).status FROM auction_pkg.close_auction(%s) r", (aid,)).fetchone()[0]
                    self.acked[aid] = st
                    self.in_flight = None
                    time.sleep(self.pause)
        except psycopg.Error as e:
            self.error = type(e).__name__


class Stuck(threading.Thread):
    """Closes one auction inside a transaction that never commits."""

    def __init__(self, dsn, aid):
        super().__init__(daemon=True)
        self.dsn, self.aid = dsn, aid
        self.ready = threading.Event()
        self.status = None

    def run(self):
        try:
            c = psycopg.connect(self.dsn)      # not autocommit: one open transaction
            self.status = c.execute("SELECT (r).status FROM auction_pkg.close_auction(%s) r",
                                    (self.aid,)).fetchone()[0]
            self.ready.set()
            c.execute("SELECT pg_sleep(600)")  # the crash ends this
        except psycopg.Error:
            self.ready.set()


class Bidder(threading.Thread):
    def __init__(self, dsn, auctions, bidders, rnd):
        super().__init__(daemon=True)
        self.dsn, self.auctions, self.bidders, self.rnd = dsn, auctions, bidders, rnd
        self.acked = []          # (auction, bidder, amount) of every acknowledged accepted bid
        self.stop = threading.Event()

    def run(self):
        price = {a: 1000 for a in self.auctions}
        try:
            with psycopg.connect(self.dsn, autocommit=True) as c:
                while not self.stop.is_set():
                    a = self.rnd.choice(self.auctions)
                    b = self.rnd.choice(self.bidders)
                    st, high = c.execute("SELECT (r).status, (r).high_bid FROM auction_pkg.place_bid(%s, %s, %s) r",
                                         (a, b, price[a])).fetchone()
                    if st == "accepted":
                        self.acked.append((a, b, price[a]))
                    price[a] = (high or price[a]) + 10
                    time.sleep(0.01)
        except psycopg.Error:
            pass


def wait_for_server(dsn, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with psycopg.connect(dsn, connect_timeout=3) as c:
                c.execute("SELECT 1")
            return time.time() - t0
        except psycopg.Error:
            time.sleep(0.5)
    return None


# ---------------------------------------------------------------- checks

def run_checks(dsn, s, before, closer, stuck, bidder, async_commit):
    checks = []

    def check(name, ok, detail, soft=False):
        status = "PASS" if ok else ("WARN" if soft else "FAIL")
        checks.append(dict(check=name, status=status, detail=detail))

    test_auctions = s["close_ids"] + [s["stuck_id"]] + s["open_ids"]
    users = [s["seller"], s["seller2"], s["stuck_bidder"]] + s["bidders"]
    with psycopg.connect(dsn) as c:
        after_start = c.execute("SELECT pg_postmaster_start_time()").fetchone()[0]
        check("server restarted", after_start > before["started"],
              f"postmaster start time {before['started']:%H:%M:%S} -> {after_start:%H:%M:%S}")

        rows = dict(c.execute("SELECT id, status::text FROM auctions WHERE id = ANY(%s)",
                              (list(closer.acked),)).fetchall())
        lost = [a for a, st in closer.acked.items()
                if st in ("closed", "closed_no_bids") and rows.get(a) != "closed"]
        n_ok = sum(1 for st in closer.acked.values() if st in ("closed", "closed_no_bids"))
        if async_commit:
            check("durability: acknowledged closes", True,
                  f"{n_ok} acknowledged, {len(lost)} lost (synchronous_commit=off allows this)", soft=bool(lost))
        else:
            check("durability: acknowledged closes", not lost and n_ok > 0,
                  f"{n_ok} acknowledged, {len(lost)} lost" + (f": {lost[:5]}" if lost else ""))

        missing = 0
        for a, b, amt in bidder.acked:
            if c.execute("SELECT 1 FROM bids WHERE auction_id=%s AND bidder_id=%s AND amount=%s",
                         (a, b, amt)).fetchone() is None:
                missing += 1
        check("durability: acknowledged bids", missing == 0 and len(bidder.acked) > 0,
              f"{len(bidder.acked)} acknowledged, {missing} lost")

        st, high, leader, winner = c.execute(
            "SELECT status::text, current_high_bid, current_high_bidder, winner_id FROM auctions WHERE id=%s",
            (s["stuck_id"],)).fetchone()
        hold = c.execute("SELECT amount FROM holds WHERE auction_id=%s AND user_id=%s",
                         (s["stuck_id"], leader)).fetchone()
        audit = c.execute("SELECT count(*) FROM audit_log WHERE auction_id=%s AND action='close_auction'",
                          (s["stuck_id"],)).fetchone()[0]
        ok = (stuck.status == "closed" and st == "open" and winner is None and high == before["stuck_high"]
              and hold is not None and hold[0] == high and audit == 0)
        check("atomicity: uncommitted close rolled back", ok,
              f"close ran ({stuck.status}) but never committed; after restart status={st}, "
              f"hold {'kept' if hold else 'MISSING'}, close audit rows {audit}")

        if closer.in_flight is not None:
            a = closer.in_flight
            st = c.execute("SELECT status::text FROM auctions WHERE id=%s", (a,)).fetchone()[0]
            nholds = c.execute("SELECT count(*) FROM holds WHERE auction_id=%s", (a,)).fetchone()[0]
            naudit = c.execute("SELECT count(*) FROM audit_log WHERE auction_id=%s AND action='close_auction' "
                               "AND outcome IN ('closed','closed_no_bids')", (a,)).fetchone()[0]
            whole = (st == "closed" and nholds == 0 and naudit == 1) or (st == "open" and naudit == 0)
            check("atomicity: close in flight at the crash", whole,
                  f"auction {a}: {st}, {nholds} holds, {naudit} close audit rows (all or nothing)")
        else:
            check("atomicity: close in flight at the crash", True, "no close was mid-statement at the crash")

        half = c.execute("SELECT count(*) FROM auctions a JOIN holds h ON h.auction_id = a.id "
                         "WHERE a.status = 'closed' AND a.id = ANY(%s)", (test_auctions,)).fetchone()[0]
        check("atomicity: no half-settled auction", half == 0, f"{half} closed auctions still hold money")

        inv = c.execute("SELECT invariant, auction_id, user_id, detail FROM auction_pkg.check_invariants() "
                        "WHERE auction_id = ANY(%s) OR user_id = ANY(%s)", (test_auctions, users)).fetchall()
        n_all = c.execute("SELECT count(*) FROM auction_pkg.check_invariants()").fetchone()[0]
        check("invariants", not inv and n_all <= before["old_violations"],
              f"{len(inv)} violations on this test's auctions and users; whole database "
              f"{before['old_violations']} before, {n_all} after" + (f": {inv[:3]}" if inv else ""))

        total, held = c.execute("SELECT sum(balance), sum(held_amount) FROM wallets WHERE user_id = ANY(%s)",
                                (users,)).fetchone()
        holds_sum = c.execute("SELECT coalesce(sum(amount), 0) FROM holds WHERE user_id = ANY(%s)",
                              (users,)).fetchone()[0]
        check("money conserved", total == before["total"] and held == holds_sum,
              f"total balance {before['total']} -> {total}; held {held} = holds {holds_sum}")

        closed = c.execute("SELECT count(*) FROM auctions WHERE status='closed' AND id = ANY(%s)",
                           (test_auctions,)).fetchone()[0]
        audited = c.execute("SELECT count(DISTINCT auction_id) FROM audit_log WHERE action='close_auction' "
                            "AND outcome IN ('closed','closed_no_bids') AND auction_id = ANY(%s)",
                            (test_auctions,)).fetchone()[0]
        check("audit matches data", closed == audited, f"{closed} closed auctions, {audited} with a close audit row")

    # life goes on: the recovered server closes the rest normally
    with psycopg.connect(dsn, autocommit=True) as c:
        statuses = [c.execute("SELECT (r).status FROM auction_pkg.close_auction(%s) r", (a,)).fetchone()[0]
                    for a in s["close_ids"] + [s["stuck_id"]]]
        left = c.execute("SELECT count(*) FROM auctions WHERE status='open' AND id = ANY(%s)",
                         (s["close_ids"] + [s["stuck_id"]],)).fetchone()[0]
        inv = c.execute("SELECT count(*) FROM auction_pkg.check_invariants() "
                        "WHERE auction_id = ANY(%s) OR user_id = ANY(%s)", (test_auctions, users)).fetchone()[0]
        newly = sum(1 for x in statuses if x in ("closed", "closed_no_bids"))
        check("still works after recovery", left == 0 and inv == 0,
              f"closed the remaining {newly} auctions (incl. the stuck one); {left} still open, {inv} violations")
    return checks


# ---------------------------------------------------------------- main

def write_report(result):
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / "crash_recovery.json").write_text(json.dumps(result, indent=2, default=str))
    lines = [
        "# Crash-recovery test", "",
        f"Run {result['when']} with `python lab/crash_test.py`"
        + (" --async-commit" if result["async_commit"] else "") + ".", "",
        "An immediate shutdown (no checkpoint, like a power cut) hit the server while auctions were being closed. "
        "The server was restarted, replayed its WAL, and the checks below ran.", "",
        "| | |", "| --- | --- |",
        f"| Auctions to close | {result['auctions']} |",
        f"| Closes acknowledged before the crash | {result['acked_closes']} |",
        f"| Bids acknowledged before the crash | {result['acked_bids']} |",
        f"| Close in flight at the crash | {result['in_flight'] or 'none'} |",
        f"| Uncommitted close (stuck transaction) | auction {result['stuck_id']} |",
        f"| Time until the server accepted connections | {result['recovery_s']:.1f} s |", "",
        "| Check | Result | Detail |", "| --- | --- | --- |",
    ]
    lines += [f"| {c['check']} | {c['status']} | {c['detail']} |" for c in result["checks"]]
    (RESULTS / "crash_recovery.md").write_text("\n".join(lines) + "\n")


def main():
    a = parse_args()
    rnd = random.Random(a.seed)
    stop_cmd, start_cmd = commands(a)

    print("setup ...", flush=True)
    s = setup(a.dsn, a.auctions, rnd)
    before = snapshot(a.dsn, s)

    stuck = Stuck(a.dsn, s["stuck_id"])
    stuck.start()
    stuck.ready.wait(30)
    bidder = Bidder(a.dsn, s["open_ids"], s["bidders"], rnd)
    bidder.start()
    closer = Closer(a.dsn, s["close_ids"], a.pause, a.async_commit)
    closer.start()

    target = max(1, int(len(s["close_ids"]) * a.crash_after))
    while len(closer.acked) < target and closer.is_alive():
        time.sleep(0.005)
    print(f"{len(closer.acked)} closes acknowledged, crashing the server (immediate shutdown) ...", flush=True)
    code, out = shell(stop_cmd)
    if code != 0:
        print(out)
        sys.exit("stop command failed; nothing was checked")
    bidder.stop.set()
    for t in (closer, bidder, stuck):
        t.join(10)

    print("restarting ...", flush=True)
    t_start = time.time()
    code, out = shell(start_cmd)
    if code != 0:
        print(out)
    waited = wait_for_server(a.dsn, a.restart_timeout)
    recovery = None if waited is None else time.time() - t_start
    if recovery is None:
        sys.exit(f"server did not come back within {a.restart_timeout:.0f} s:\n{out}")
    print(f"server back after {recovery:.1f} s, checking ...", flush=True)

    checks = run_checks(a.dsn, s, before, closer, stuck, bidder, a.async_commit)
    width = max(len(c["check"]) for c in checks)
    for c in checks:
        print(f"[{c['status']:4}] {c['check']:<{width}}  {c['detail']}")
    result = dict(when=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), async_commit=a.async_commit,
                  auctions=len(s["close_ids"]), acked_closes=len(closer.acked), acked_bids=len(bidder.acked),
                  in_flight=closer.in_flight, stuck_id=s["stuck_id"], recovery_s=recovery, checks=checks)
    if a.report:
        write_report(result)
        print(f"report: {RESULTS / 'crash_recovery.md'}")
    failed = sum(1 for c in checks if c["status"] == "FAIL")
    print(f"\n{len(checks) - failed} of {len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
