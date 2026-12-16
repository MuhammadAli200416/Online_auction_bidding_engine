"""Bidding-war simulator: many bidders fire at once, then the anomaly detector runs.

Examples (from the project folder, after db/rebuild):
    python lab/bidding_war.py --mode naive --bidders 40 --delay 0.05     # anomalies appear
    python lab/bidding_war.py --mode safe  --bidders 40                  # 0 violations
    python lab/bidding_war.py --mode naive --auctions 3 --bidders 60     # spread over several auctions
    python lab/bidding_war.py --mode naive --scenario crossing --bidders 20 --delay 0.05   # deadlocks
    python lab/bidding_war.py --mode safe --isolation serializable --json results/safe_ser.json

What one run does:
  1. Creates fresh auctions (so earlier runs do not interfere) and picks
     bidders with enough money.
  2. Starts one thread per bidder, each with its own database connection.
  3. Each round, every thread reads the current high bid, waits at a
     BARRIER, and then all of them call place_bid at the same instant.
     The barrier is what makes races reproducible: without it, threads
     start a few ms apart and rarely collide.
  4. Deadlocks (40P01) and serialization failures (40001) abort the whole
     transaction. As CLAUDE.md says, they are logged to audit_log in a
     SEPARATE transaction (the failed one is gone), then retried.
  5. Runs auction_pkg.check_invariants() on the run's auctions and bidders,
     and prints throughput, latency and anomaly counts.

Scenarios:
  crowd     every bidder bids on randomly chosen auctions (lost updates)
  crossing  bidders work in pairs: A leads auction X, B leads auction Y,
            then A bids on Y while B bids on X at the same instant. Each
            transaction touches both wallets; the naive version locks them
            in opposite orders, so they deadlock. The safe version locks
            the lowest user id first, so it cannot.

Strategies here: naive (place_bid_naive) and safe (place_bid, row locks).
The optimistic and Serializable-with-retry strategies are added later by
the concurrency module; this script is the harness they plug into.
"""

import argparse
import json
import random
from types import SimpleNamespace
import statistics
import threading
import time
from collections import Counter
from pathlib import Path

import psycopg
from psycopg import errors

ISOLATION = {
    "read_committed": psycopg.IsolationLevel.READ_COMMITTED,
    "repeatable_read": psycopg.IsolationLevel.REPEATABLE_READ,
    "serializable": psycopg.IsolationLevel.SERIALIZABLE,
}
RETRYABLE = (errors.DeadlockDetected, errors.SerializationFailure)
DEFAULTS = dict(dsn="dbname=auction_db", mode="safe", bidders=20, auctions=1, rounds=5, scenario="crowd",
                isolation="read_committed", delay=0.0, retries=3, seed=None)


class LabError(Exception):
    """The run cannot start (no seller, not enough clean bidders, bad options)."""


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dsn", default="dbname=auction_db", help="libpq connection string")
    p.add_argument("--mode", choices=["naive", "safe"], default="safe")
    p.add_argument("--bidders", type=int, default=20, help="concurrent bidders (one connection each, max ~90)")
    p.add_argument("--auctions", type=int, default=1, help="fresh auctions to bid on")
    p.add_argument("--rounds", type=int, default=5, help="bids per bidder (crossing: always 1)")
    p.add_argument("--scenario", choices=["crowd", "crossing"], default="crowd")
    p.add_argument("--isolation", choices=list(ISOLATION), default="read_committed")
    p.add_argument("--delay", type=float, default=0.0,
                   help="naive only: seconds between read and write, widens the race window")
    p.add_argument("--retries", type=int, default=3, help="retries after a deadlock or serialization failure")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--json", type=Path, default=None, help="also write the results to this JSON file")
    return p.parse_args()


def setup(conn, n_auctions, n_bidders, rnd):
    """Create fresh auctions and choose bidders with enough free money."""
    with conn.cursor() as cur:
        cur.execute("SELECT u.id FROM users u JOIN wallets w ON w.user_id = u.id "
                    "WHERE u.role IN ('seller', 'admin') ORDER BY u.id LIMIT 1")
        row = cur.fetchone()
        if row is None:
            raise LabError("no seller in the database: run the rebuild with the demo seed, or the bulk generator")
        seller = row[0]
        cur.execute("SELECT id FROM categories ORDER BY id LIMIT 1")
        category = cur.fetchone()[0]
        auctions = []
        for i in range(n_auctions):
            cur.execute("SELECT auction_pkg.create_auction(%s, %s, 'collectible', %s, 1000, 10, "
                        "clock_timestamp() + interval '1 hour')",
                        (seller, category, f"Lab lot {int(time.time())}-{i}"))
            auctions.append(cur.fetchone()[0])
        # skip users already caught in a violation (e.g. by an earlier naive run),
        # so this run's report only shows what this run did
        cur.execute("SELECT u.id FROM users u JOIN wallets w ON w.user_id = u.id "
                    "WHERE u.role = 'bidder' AND w.balance - w.held_amount >= 1000000 "
                    "AND u.id NOT IN (SELECT user_id FROM auction_pkg.check_invariants() "
                    "                 WHERE user_id IS NOT NULL)")
        candidates = [r[0] for r in cur.fetchall()]
    conn.commit()
    if len(candidates) < n_bidders:
        raise LabError(f"only {len(candidates)} clean bidders with 1,000,000 free; "
                         "run db/seed/generate_bulk.py, or rebuild after naive runs")
    return auctions, rnd.sample(candidates, n_bidders)


def log_failure(dsn, auction, bidder, amount, exc, attempt):
    """Write the failure in its own transaction: the bid's transaction was rolled back."""
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("SELECT auction_pkg._log('lab_error', %s, %s, %s, %s, %s, %s::jsonb)",
                  (auction, bidder, amount, exc.sqlstate, str(exc).splitlines()[0],
                   json.dumps({"attempt": attempt})))


class Bidder(threading.Thread):
    def __init__(self, args, bidder_id, auctions, barrier, seed):
        super().__init__(daemon=True)
        self.args, self.bidder_id, self.auctions, self.barrier = args, bidder_id, auctions, barrier
        self.rnd = random.Random(seed)
        self.statuses, self.errors = Counter(), Counter()
        self.latencies, self.retries = [], 0

    def run(self):
        a = self.args
        with psycopg.connect(a.dsn) as conn:
            conn.isolation_level = ISOLATION[a.isolation]
            for _ in range(a.rounds):
                auction = self.rnd.choice(self.auctions)
                # what a real user does: look at the price, then bid a bit above it
                row = conn.execute("SELECT COALESCE(current_high_bid, start_price - min_increment), min_increment "
                                   "FROM auctions WHERE id = %s", (auction,)).fetchone()
                conn.commit()
                amount = row[0] + row[1] * self.rnd.randint(1, 5)
                try:
                    self.barrier.wait(timeout=60)
                except threading.BrokenBarrierError:
                    pass
                self.bid(conn, auction, amount)

    def bid(self, conn, auction, amount):
        a = self.args
        if a.mode == "naive":
            sql, params = "SELECT (r).status FROM auction_pkg.place_bid_naive(%s, %s, %s, %s) r", \
                          (auction, self.bidder_id, amount, a.delay)
        else:
            sql, params = "SELECT (r).status FROM auction_pkg.place_bid(%s, %s, %s) r", \
                          (auction, self.bidder_id, amount)
        start = time.perf_counter()
        for attempt in range(a.retries + 1):
            try:
                status = conn.execute(sql, params).fetchone()[0]
                conn.commit()
                self.statuses[status] += 1
                break
            except RETRYABLE as exc:
                conn.rollback()
                self.errors[type(exc).__name__] += 1
                log_failure(a.dsn, auction, self.bidder_id, amount, exc, attempt)
                if attempt == a.retries:
                    self.statuses["gave_up"] += 1
                else:
                    self.retries += 1
                    time.sleep(self.rnd.uniform(0.001, 0.02) * (attempt + 1))   # back off, then retry
            except psycopg.Error as exc:
                conn.rollback()
                self.errors[type(exc).__name__] += 1
                self.statuses["error"] += 1
                break
        self.latencies.append(time.perf_counter() - start)


def percentile(values, p):
    if not values:
        return 0.0
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


def run_war(**params) -> dict:
    """Run one bidding war and return the results. Used by main() and by the API's simulator."""
    args = SimpleNamespace(**{**DEFAULTS, **params})
    if args.mode not in ("naive", "safe") or args.scenario not in ("crowd", "crossing") \
            or args.isolation not in ISOLATION:
        raise LabError("unknown mode, scenario or isolation level")
    if not 2 <= args.bidders <= 90:
        raise LabError("bidders must be between 2 and 90 (PostgreSQL allows 100 connections)")
    rnd = random.Random(args.seed)

    if args.scenario == "crossing":
        if args.bidders % 2:
            raise LabError("crossing needs an even number of bidders")
        args.auctions, args.rounds = args.bidders, 1

    with psycopg.connect(args.dsn) as conn:
        auctions, bidder_ids = setup(conn, args.auctions, args.bidders, rnd)
        if args.scenario == "crossing":
            # bidder i leads auction i (safe procedure, so the start state is clean),
            # then targets the auction its partner leads
            for a, b in zip(auctions, bidder_ids):
                conn.execute("SELECT auction_pkg.place_bid(%s, %s, 1000)", (a, b))
            conn.commit()
            targets = [[auctions[i ^ 1]] for i in range(len(bidder_ids))]
        else:
            targets = [auctions] * len(bidder_ids)

    barrier = threading.Barrier(args.bidders)
    threads = [Bidder(args, b, t, barrier, rnd.random()) for b, t in zip(bidder_ids, targets)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    wall = time.perf_counter() - t0

    statuses, errs, latencies, retries = Counter(), Counter(), [], 0
    for t in threads:
        statuses.update(t.statuses)
        errs.update(t.errors)
        latencies += t.latencies
        retries += t.retries

    with psycopg.connect(args.dsn) as conn:
        violations = conn.execute(
            "SELECT invariant, count(*) FROM auction_pkg.check_invariants() "
            "WHERE auction_id = ANY(%s) OR user_id = ANY(%s) GROUP BY 1 ORDER BY 1",
            (auctions, bidder_ids)).fetchall()
        finals = conn.execute(
            "SELECT a.id, a.current_high_bid, a.current_high_bidder, max(b.amount), count(b.id) "
            "FROM auctions a LEFT JOIN bids b ON b.auction_id = a.id WHERE a.id = ANY(%s) "
            "GROUP BY a.id ORDER BY a.id", (auctions,)).fetchall()

    attempts = len(latencies)
    return {
        "mode": args.mode, "scenario": args.scenario, "isolation": args.isolation, "bidders": args.bidders,
        "auctions": args.auctions, "rounds": args.rounds, "delay": args.delay,
        "attempts": attempts, "wall_seconds": round(wall, 3),
        "throughput_per_s": round(attempts / wall, 1) if wall else 0,
        "latency_ms": {"p50": round(percentile(latencies, 50) * 1000, 1),
                       "p95": round(percentile(latencies, 95) * 1000, 1),
                       "mean": round(statistics.fmean(latencies) * 1000, 1) if latencies else 0},
        "statuses": dict(statuses), "errors": dict(errs),
        "retries_per_1000": round(1000 * retries / attempts, 1) if attempts else 0,
        "violations": {name: n for name, n in violations},
        "auction_ids": auctions,
        "finals": [{"auction_id": a, "high_bid": float(h) if h is not None else None, "high_bidder": l,
                    "best_bid": float(m) if m is not None else None, "bids": n,
                    "lost_update": h != m} for a, h, l, m, n in finals],
    }


def print_report(r: dict):
    print(f"\n== {r['mode']} | {r['scenario']} | {r['isolation']} | {r['bidders']} bidders x {r['rounds']} rounds "
          f"on {r['auctions']} auction(s)")
    print(f"attempts {r['attempts']} in {r['wall_seconds']:.2f} s = {r['throughput_per_s']} bids/s, "
          f"p50 {r['latency_ms']['p50']} ms, p95 {r['latency_ms']['p95']} ms")
    print("outcomes:", ", ".join(f"{k} {v}" for k, v in Counter(r["statuses"]).most_common()))
    if r["errors"]:
        print("errors:  ", ", ".join(f"{k} {v}" for k, v in Counter(r["errors"]).most_common()),
              f"| retries per 1000 bids: {r['retries_per_1000']}")
    for f in r["finals"]:
        if len(r["finals"]) > 5 and not f["lost_update"]:
            continue                       # many auctions: only show the broken ones
        flag = "   <-- stored high bid is not the best bid (lost update)" if f["lost_update"] else ""
        print(f"auction {f['auction_id']}: high {f['high_bid']} by user {f['high_bidder']}, "
              f"best bid {f['best_bid']}, {f['bids']} bids{flag}")
    if r["violations"]:
        print("INVARIANT VIOLATIONS:", ", ".join(f"{k} {v}" for k, v in r["violations"].items()))
    else:
        print("invariants: all hold (0 violations)")


def main():
    args = parse_args()
    params = {k: v for k, v in vars(args).items() if k != "json"}
    try:
        result = run_war(**params)
    except LabError as exc:
        raise SystemExit(str(exc))
    print_report(result)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(result, indent=2, default=str))
        print(f"wrote {args.json}")


if __name__ == "__main__":
    main()
