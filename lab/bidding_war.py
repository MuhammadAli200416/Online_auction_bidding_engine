"""Bidding-war simulator: many bidders fire at once, then the anomaly detector runs.

Examples (from the project folder, after db/rebuild):
    python lab/bidding_war.py --mode naive --bidders 40 --delay 0.05     # lost updates
    python lab/bidding_war.py --mode safe  --bidders 40                  # 0 violations
    python lab/bidding_war.py --mode optimistic --bidders 40 --delay 0.02   # 0 violations, retries
    python lab/bidding_war.py --mode naive --scenario crossing --bidders 20 --delay 0.05   # deadlocks
    python lab/bidding_war.py --mode naive --scenario closing_race --bidders 20 --delay 0.1
    python lab/bidding_war.py --mode safe --isolation serializable --json results/safe_ser.json

What one run does:
  1. Creates fresh auctions (so earlier runs do not interfere) and picks
     bidders with enough money.
  2. Starts one thread per bidder, each with its own database connection.
  3. Each round, every thread reads the current high bid, waits at a
     BARRIER, and then all of them call the procedure at the same instant.
     The barrier is what makes races reproducible: without it, threads
     start a few ms apart and rarely collide.
  4. Deadlocks (40P01) and serialization failures (40001) abort the whole
     transaction. As CLAUDE.md says, they are logged to audit_log in a
     SEPARATE transaction (the failed one is gone), then retried. The
     optimistic strategy's 'version_conflict' is a normal status (the
     procedure logged it itself) and is retried the same way.
  5. Runs auction_pkg.check_invariants() on the run's auctions and bidders,
     and prints throughput, latency, lock waits and anomaly counts.

Strategies (--mode):
  naive       place_bid_naive / set_max_bid_naive: no locks, deliberate bugs
  safe        place_bid / set_max_bid: pessimistic row locks (SELECT ... FOR UPDATE)
  optimistic  place_bid_optimistic: read without a lock, validate the row's
              version before writing, retry on 'version_conflict'
              (proxy_race uses set_max_bid: there is no optimistic proxy version)
  Combine any of them with --isolation. "Serializable with retry" is the
  naive code under --isolation serializable: no locks in the code, the
  database detects the conflicts and the harness retries.

Scenarios (--scenario):
  crowd             everybody bids on the same few auctions (lost update)
  crossing          pairs: A leads X, B leads Y, then A bids on Y while B bids
                    on X; the naive wallet order deadlocks
  write_skew        each bidder has 1,500 and bids 1,000 on two auctions at
                    the same instant; both balance checks pass in the naive
                    version, and only the CHECK constraint stops the overspend
  closing_race      bids arrive just before the deadline while close_auction
                    runs at the deadline; the naive version accepts bids
                    after the close (needs --delay, e.g. 0.1)
  double_extension  everybody bids in the last seconds; the naive anti-sniping
                    adds extend_by once per bid (stacking)
  proxy_race        pairs set a proxy maximum on the same auction at the same
                    instant; the naive version can crown the lower maximum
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
MODES = ("naive", "safe", "optimistic")
SCENARIOS = ("crowd", "crossing", "write_skew", "closing_race", "double_extension", "proxy_race")
PAIRED = ("crossing", "write_skew", "proxy_race")          # need an even number of bidders
DEFAULTS = dict(dsn="dbname=auction_db", mode="safe", bidders=20, auctions=1, rounds=5, scenario="crowd",
                isolation="read_committed", delay=0.0, retries=3, seed=None)


class LabError(Exception):
    """The run cannot start (no seller, not enough clean bidders, bad options)."""


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dsn", default="dbname=auction_db", help="libpq connection string")
    p.add_argument("--mode", choices=MODES, default="safe")
    p.add_argument("--bidders", type=int, default=20, help="concurrent bidders (one connection each, max ~90)")
    p.add_argument("--auctions", type=int, default=1, help="crowd only: fresh auctions to bid on")
    p.add_argument("--rounds", type=int, default=5, help="crowd only: bids per bidder (other scenarios: 1)")
    p.add_argument("--scenario", choices=SCENARIOS, default="crowd")
    p.add_argument("--isolation", choices=list(ISOLATION), default="read_committed")
    p.add_argument("--delay", type=float, default=0.0,
                   help="naive and optimistic: seconds between read and write, widens the race window")
    p.add_argument("--retries", type=int, default=3, help="retries after a deadlock or serialization failure")
    p.add_argument("--seed", type=int, default=None)
    p.add_argument("--json", type=Path, default=None, help="also write the results to this JSON file")
    return p.parse_args()


def _seller_and_category(cur):
    cur.execute("SELECT u.id FROM users u JOIN wallets w ON w.user_id = u.id "
                "WHERE u.role IN ('seller', 'admin') ORDER BY u.id LIMIT 1")
    row = cur.fetchone()
    if row is None:
        raise LabError("no seller in the database: run the rebuild with the demo seed, or the bulk generator")
    cur.execute("SELECT id FROM categories ORDER BY id LIMIT 1")
    return row[0], cur.fetchone()[0]


def new_auctions(cur, n, ends_in="1 hour", window="10 seconds", extend_by="30 seconds"):
    seller, category = _seller_and_category(cur)
    tag = int(time.time() * 1000)
    ids = []
    for i in range(n):
        cur.execute("SELECT auction_pkg.create_auction(%s, %s, 'collectible', %s, 1000, 10, "
                    "clock_timestamp() + %s::interval, NULL, '{}'::jsonb, NULL, %s::interval, %s::interval)",
                    (seller, category, f"Lab lot {tag}-{i}", ends_in, window, extend_by))
        ids.append(cur.fetchone()[0])
    return ids


def clean_bidders(cur, n, rnd):
    """Bidders with 1,000,000 free, skipping users already caught in a violation
    (e.g. by an earlier naive run), so this run's report only shows what this run did."""
    cur.execute("SELECT u.id FROM users u JOIN wallets w ON w.user_id = u.id "
                "WHERE u.role = 'bidder' AND w.balance - w.held_amount >= 1000000 "
                "AND u.id NOT IN (SELECT user_id FROM auction_pkg.check_invariants() "
                "                 WHERE user_id IS NOT NULL)")
    candidates = [r[0] for r in cur.fetchall()]
    if len(candidates) < n:
        raise LabError(f"only {len(candidates)} clean bidders with 1,000,000 free; "
                       "run db/seed/generate_bulk.py, or rebuild after naive runs")
    return rnd.sample(candidates, n)


def setup(conn, args, rnd):
    """Create the scenario's auctions and give every thread its bidder and actions.

    An action is (kind, auctions, amount): kind 'bid' or 'max'; auctions is the
    list to pick from; amount None means "look at the price and bid above it".
    Every thread gets the same number of actions (one barrier per round).
    """
    n, sc = args.bidders, args.scenario
    extra = {}
    with conn.cursor() as cur:
        if sc == "crowd":
            auctions = new_auctions(cur, args.auctions)
            bidders = clean_bidders(cur, n, rnd)
            plans = [[("bid", auctions, None)] * args.rounds for _ in bidders]
        elif sc == "crossing":
            auctions = new_auctions(cur, n)
            bidders = clean_bidders(cur, n, rnd)
            # bidder i leads auction i (safe procedure, so the start state is clean),
            # then targets the auction its partner leads
            for a, b in zip(auctions, bidders):
                cur.execute("SELECT auction_pkg.place_bid(%s, %s, 1000)", (a, b))
            plans = [[("bid", [auctions[i ^ 1]], None)] for i in range(n)]
        elif sc == "write_skew":
            # fresh bidders with 1,500 each; two threads per bidder, one per auction
            tag = int(time.time() * 1000)
            people = []
            for i in range(n // 2):
                cur.execute("SELECT auction_pkg.create_user(%s, %s, 'bidder', 1500)",
                            (f"Lab skew {tag}-{i}", f"skew{tag}-{i}@lab.test"))
                people.append(cur.fetchone()[0])
            auctions = new_auctions(cur, n)
            bidders = [people[i // 2] for i in range(n)]
            plans = [[("bid", [auctions[i]], 1000)] for i in range(n)]
        elif sc == "closing_race":
            # one auction per bidder, all ending at the same moment; no anti-sniping,
            # so the deadline cannot move
            auctions = new_auctions(cur, n, ends_in="3 seconds", window="0 seconds")
            bidders = clean_bidders(cur, n, rnd)
            plans = [[("bid", [auctions[i]], 1000)] for i in range(n)]
            cur.execute("SELECT max(ends_at), clock_timestamp() FROM auctions WHERE id = ANY(%s)", (auctions,))
            ends_at, db_now = cur.fetchone()
            extra["deadline"] = time.time() + (ends_at - db_now).total_seconds()
        elif sc == "double_extension":
            # deadline inside the snipe window from the start: every accepted bid is "late"
            k = max(1, n // 10)
            auctions = new_auctions(cur, k, ends_in="6 seconds", window="10 seconds", extend_by="30 seconds")
            bidders = clean_bidders(cur, n, rnd)
            plans = [[("bid", [auctions[i % k]], None)] for i in range(n)]
            cur.execute("SELECT id, ends_at FROM auctions WHERE id = ANY(%s)", (auctions,))
            extra["original_ends"] = dict(cur.fetchall())
        elif sc == "proxy_race":
            auctions = new_auctions(cur, n // 2)
            bidders = clean_bidders(cur, n, rnd)
            maxes = []
            for _ in auctions:
                lo, hi = sorted(rnd.sample(range(150, 500), 2))
                maxes += [lo * 10, hi * 10] if rnd.random() < 0.5 else [hi * 10, lo * 10]
            plans = [[("max", [auctions[i // 2]], maxes[i])] for i in range(n)]
            extra["maxes"] = {(auctions[i // 2], bidders[i]): maxes[i] for i in range(n)}
        else:
            raise LabError(f"unknown scenario {sc}")
    conn.commit()
    return auctions, bidders, plans, extra


def log_failure(dsn, auction, bidder, amount, exc, attempt):
    """Write the failure in its own transaction: the bid's transaction was rolled back."""
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute("SELECT auction_pkg._log('lab_error', %s, %s, %s, %s, %s, %s::jsonb)",
                  (auction, bidder, amount, exc.sqlstate, str(exc).splitlines()[0],
                   json.dumps({"attempt": attempt})))


class Bidder(threading.Thread):
    def __init__(self, args, bidder_id, plan, barrier, seed, fire_at=None):
        super().__init__(daemon=True)
        self.args, self.bidder_id, self.plan, self.barrier = args, bidder_id, plan, barrier
        self.fire_at = fire_at
        self.rnd = random.Random(seed)
        self.statuses, self.errors = Counter(), Counter()
        self.latencies, self.retries = [], 0

    def price(self, conn, auction):
        # what a real user does: look at the price, then bid a bit above it
        row = conn.execute("SELECT COALESCE(current_high_bid, start_price - min_increment), min_increment "
                           "FROM auctions WHERE id = %s", (auction,)).fetchone()
        conn.commit()
        return row[0] + row[1] * self.rnd.randint(1, 5)

    def run(self):
        with psycopg.connect(self.args.dsn) as conn:
            conn.isolation_level = ISOLATION[self.args.isolation]
            for kind, auctions, amount in self.plan:
                auction = self.rnd.choice(auctions)
                fixed = amount is not None
                amount = amount if fixed else self.price(conn, auction)
                try:
                    self.barrier.wait(timeout=60)
                except threading.BrokenBarrierError:
                    pass
                if self.fire_at:                     # closing race: fire just before the deadline
                    time.sleep(max(0.0, self.fire_at - time.time()))
                self.act(conn, kind, auction, amount, fixed)

    def sql(self, kind, auction, amount):
        a, b = self.args, self.bidder_id
        if kind == "max":
            if a.mode == "naive":
                return "SELECT (r).status FROM auction_pkg.set_max_bid_naive(%s, %s, %s, %s) r", (auction, b, amount, a.delay)
            return "SELECT (r).status FROM auction_pkg.set_max_bid(%s, %s, %s) r", (auction, b, amount)
        if a.mode == "naive":
            return "SELECT (r).status FROM auction_pkg.place_bid_naive(%s, %s, %s, %s) r", (auction, b, amount, a.delay)
        if a.mode == "optimistic":
            return "SELECT (r).status FROM auction_pkg.place_bid_optimistic(%s, %s, %s, %s) r", (auction, b, amount, a.delay)
        return "SELECT (r).status FROM auction_pkg.place_bid(%s, %s, %s) r", (auction, b, amount)

    def act(self, conn, kind, auction, amount, fixed):
        a = self.args
        start = time.perf_counter()
        for attempt in range(a.retries + 1):
            sql, params = self.sql(kind, auction, amount)
            last = attempt == a.retries
            try:
                status = conn.execute(sql, params).fetchone()[0]
                conn.commit()                        # also commits the audit row of a conflict
                if status == "version_conflict" and not last:
                    self.errors["VersionConflict"] += 1
                    self.retries += 1
                    time.sleep(self.rnd.uniform(0.001, 0.01) * (attempt + 1))
                    if not fixed:                    # look at the new price, bid above it again
                        amount = self.price(conn, auction)
                    continue
                self.statuses["gave_up" if status == "version_conflict" else status] += 1
                break
            except RETRYABLE as exc:
                conn.rollback()
                self.errors[type(exc).__name__] += 1
                log_failure(a.dsn, auction, self.bidder_id, amount, exc, attempt)
                if last:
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


class Closer(threading.Thread):
    """closing_race: closes every auction the moment its deadline passes."""

    def __init__(self, dsn, auctions, deadline):
        super().__init__(daemon=True)
        self.dsn, self.auctions, self.deadline = dsn, auctions, deadline
        self.statuses = Counter()

    def run(self):
        time.sleep(max(0.0, self.deadline - time.time()))
        with psycopg.connect(self.dsn, autocommit=True) as c:
            pending = list(self.auctions)
            t0 = time.time()
            while pending and time.time() - t0 < 10:
                for a in list(pending):
                    st = c.execute("SELECT (r).status FROM auction_pkg.close_auction(%s) r", (a,)).fetchone()[0]
                    if st != "not_ended":
                        self.statuses[st] += 1
                        pending.remove(a)
                time.sleep(0.002)


class LockSampler(threading.Thread):
    """Samples pg_stat_activity every 10 ms: sessions of this database waiting
    for a lock. samples x 10 ms approximates the total lock-wait time."""

    def __init__(self, dsn, every=0.01):
        super().__init__(daemon=True)
        self.dsn, self.every = dsn, every
        self.samples, self.peak = 0, 0
        self.stop = threading.Event()

    def run(self):
        try:
            with psycopg.connect(self.dsn, autocommit=True) as c:
                while not self.stop.is_set():
                    n = c.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                                  "AND wait_event_type = 'Lock'").fetchone()[0]
                    self.samples += n
                    self.peak = max(self.peak, n)
                    time.sleep(self.every)
        except psycopg.Error:
            pass


def percentile(values, p):
    if not values:
        return 0.0
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


def findings_for(conn, args, auctions, bidders, extra, statuses, errs, closer):
    """Scenario-specific evidence, next to the generic invariant check."""
    sc, f = args.scenario, {}
    if sc == "write_skew":
        f["overspend_stopped_by_check_constraint"] = errs.get("CheckViolation", 0)
        f["insufficient_funds"] = statuses.get("insufficient_funds", 0)
        f["overdrawn_wallets"] = conn.execute(
            "SELECT count(*) FROM wallets WHERE user_id = ANY(%s) AND held_amount > balance",
            (list(set(bidders)),)).fetchone()[0]
    elif sc == "closing_race":
        f["bids_after_close"] = conn.execute(
            "SELECT count(*) FROM bids b JOIN auctions a ON a.id = b.auction_id "
            "WHERE a.id = ANY(%s) AND a.closed_at IS NOT NULL AND b.created_at > a.closed_at",
            (auctions,)).fetchone()[0]
        f["closes"] = dict(closer.statuses) if closer else {}
    elif sc == "double_extension":
        rows = conn.execute(
            "SELECT a.id, a.ends_at, a.extension_count, a.extend_by, max(b.created_at) "
            "FROM auctions a LEFT JOIN bids b ON b.auction_id = a.id WHERE a.id = ANY(%s) "
            "GROUP BY a.id", (auctions,)).fetchall()
        moved = [(ends - extra["original_ends"][a]).total_seconds() for a, ends, _, _, _ in rows]
        past_last = [(ends - last).total_seconds() for _, ends, _, _, last in rows if last]
        f["max_extensions"] = max(r[2] for r in rows)
        f["max_deadline_moved_s"] = round(max(moved), 1)
        f["max_seconds_after_last_bid"] = round(max(past_last), 1) if past_last else None
        f["extend_by_s"] = rows[0][3].total_seconds()
        f["stacked_auctions"] = sum(1 for _, ends, n, ext, last in rows
                                    if n and last and (ends - last).total_seconds() > ext.total_seconds() + 1)
    elif sc == "proxy_race":
        wrong_leader = wrong_price = 0
        for a in auctions:
            leader, high, inc = conn.execute("SELECT current_high_bidder, current_high_bid, min_increment "
                                             "FROM auctions WHERE id = %s", (a,)).fetchone()
            pair = sorted(((m, b) for (aa, b), m in extra["maxes"].items() if aa == a), reverse=True)
            (hi, hi_b), (lo, _) = pair[0], pair[1]
            if leader != hi_b:
                wrong_leader += 1
            elif high != min(hi, lo + inc):
                wrong_price += 1
        f["wrong_leader"], f["wrong_price"] = wrong_leader, wrong_price
    return f


def run_war(**params) -> dict:
    """Run one bidding war and return the results. Used by main(), the API's simulator and the benchmark."""
    args = SimpleNamespace(**{**DEFAULTS, **params})
    if args.mode not in MODES or args.scenario not in SCENARIOS or args.isolation not in ISOLATION:
        raise LabError("unknown mode, scenario or isolation level")
    if not 2 <= args.bidders <= 90:
        raise LabError("bidders must be between 2 and 90 (PostgreSQL allows 100 connections)")
    if args.scenario in PAIRED and args.bidders % 2:
        raise LabError(f"{args.scenario} needs an even number of bidders")
    if args.scenario != "crowd":
        args.rounds = 1
    rnd = random.Random(args.seed)

    with psycopg.connect(args.dsn) as conn:
        auctions, bidder_ids, plans, extra = setup(conn, args, rnd)
    args.auctions = len(auctions)

    barrier = threading.Barrier(args.bidders)
    fire_at = extra["deadline"] - 0.03 if "deadline" in extra else None
    threads = [Bidder(args, b, plan, barrier, rnd.random(), fire_at) for b, plan in zip(bidder_ids, plans)]
    closer = Closer(args.dsn, auctions, extra["deadline"]) if "deadline" in extra else None
    sampler = LockSampler(args.dsn)
    sampler.start()
    t0 = time.perf_counter()
    for t in threads + ([closer] if closer else []):
        t.start()
    for t in threads + ([closer] if closer else []):
        t.join()
    wall = time.perf_counter() - t0
    sampler.stop.set()
    sampler.join()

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
        findings = findings_for(conn, args, auctions, bidder_ids, extra, statuses, errs, closer)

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
        "retries": retries,
        "retries_per_1000": round(1000 * retries / attempts, 1) if attempts else 0,
        "lock_wait_ms": round(sampler.samples * sampler.every * 1000),
        "max_waiting": sampler.peak,
        "violations": {name: n for name, n in violations},
        "findings": findings,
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
    print(f"lock waits ~{r['lock_wait_ms']} ms in total (at most {r['max_waiting']} sessions waiting at once)")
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
    if r.get("findings"):
        print("findings:", ", ".join(f"{k} {v}" for k, v in r["findings"].items()))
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
