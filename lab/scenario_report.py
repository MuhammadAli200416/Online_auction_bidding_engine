"""Run every failure scenario with the unsafe code and with its fix; write one table.

    python lab/scenario_report.py                    # about 30 s, uses DATABASE_URL or auction_test
    python lab/scenario_report.py --dsn "dbname=auction_db"

Writes docs/results/scenarios.md and scenarios.json: the evidence for brief
section 8 (each failure reproduced, then gone with its fix).
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from lab.bidding_war import run_war  # noqa: E402

# (failure, run label, params, what to report)
RUNS = [
    ("Lost update", "naive", dict(mode="naive", bidders=40, rounds=5, delay=0.05)),
    ("Lost update", "row locks", dict(mode="safe", bidders=40, rounds=5)),
    ("Lost update", "optimistic", dict(mode="optimistic", bidders=40, rounds=5, auctions=4, delay=0.01, retries=8)),
    ("Lost update", "naive at Serializable + retry",
     dict(mode="naive", bidders=40, rounds=5, isolation="serializable", delay=0.02, retries=8)),
    ("Deadlock", "naive", dict(mode="naive", scenario="crossing", bidders=20, delay=0.05)),
    ("Deadlock", "lock ordering", dict(mode="safe", scenario="crossing", bidders=20)),
    ("Write skew", "naive", dict(mode="naive", scenario="write_skew", bidders=20, delay=0.05)),
    ("Write skew", "wallet lock", dict(mode="safe", scenario="write_skew", bidders=20)),
    ("Closing race", "naive", dict(mode="naive", scenario="closing_race", bidders=20, delay=0.1)),
    ("Closing race", "row lock + clock_timestamp()", dict(mode="safe", scenario="closing_race", bidders=20)),
    ("Double extension", "naive", dict(mode="naive", scenario="double_extension", bidders=20, delay=0.05)),
    ("Double extension", "greatest() under the lock", dict(mode="safe", scenario="double_extension", bidders=20)),
    ("Proxy-bid race", "naive", dict(mode="naive", scenario="proxy_race", bidders=20, delay=0.05)),
    ("Proxy-bid race", "one-step resolution", dict(mode="safe", scenario="proxy_race", bidders=20)),
]


def evidence(failure, r):
    f = r["findings"]
    if failure == "Lost update":
        lost = sum(1 for x in r["finals"] if x["lost_update"])
        return f"{lost} of {len(r['finals'])} auctions store a high bid below the best bid"
    if failure == "Deadlock":
        return f"{r['errors'].get('DeadlockDetected', 0)} deadlocks, p95 {r['latency_ms']['p95']:.0f} ms"
    if failure == "Write skew":
        return (f"{f['overspend_stopped_by_check_constraint']} overspends stopped only by the CHECK constraint, "
                f"{f['insufficient_funds']} clean insufficient_funds")
    if failure == "Closing race":
        return f"{f['bids_after_close']} bids stored after the close"
    if failure == "Double extension":
        return (f"deadline {f['max_seconds_after_last_bid']} s after the last bid (extend_by "
                f"{f['extend_by_s']:.0f} s), most extensions on one auction: {f['max_extensions']}")
    if failure == "Proxy-bid race":
        return f"{f['wrong_leader']} auctions led by the lower maximum, {f['wrong_price']} at the wrong price"
    return ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "dbname=auction_test"))
    ap.add_argument("--out", type=Path, default=ROOT / "docs" / "results")
    args = ap.parse_args()
    rows, raw = [], []
    for failure, label, params in RUNS:
        r = run_war(dsn=args.dsn, seed=11, **params)
        v = sum(r["violations"].values())
        retries = r["retries_per_1000"]
        rows.append(f"| {failure} | {label} | {r['attempts']} | {v} | {evidence(failure, r)} | {retries:.0f} | "
                    f"{r['statuses'].get('gave_up', 0)} | {r['latency_ms']['p95']:.0f} |")
        print(rows[-1], flush=True)
        r.pop("finals", None)
        raw.append({"failure": failure, "run": label, "params": params, "result": r})
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    md = ["# Concurrency failures and their fixes", "",
          f"Run {when} with `python lab/scenario_report.py`. Each line is one bidding war: all bidders wait at a "
          "barrier and fire at the same instant; the naive runs add a short `pg_sleep` between read and write "
          "to widen the race window. Violations are rows from `auction_pkg.check_invariants()` on the run's "
          "own auctions and bidders.", "",
          "| Failure | Run | Bids | Violations | Evidence | Retries / 1000 | Gave up | p95 ms |",
          "| --- | --- | ---: | ---: | --- | ---: | ---: | ---: |"] + rows + [
          "", "Gave up = still conflicting after the last retry (the bid is reported as failed, nothing is "
          "half written). Optimistic control under this much contention retries a lot; see the benchmark."]
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "scenarios.md").write_text("\n".join(md) + "\n")
    (args.out / "scenarios.json").write_text(json.dumps({"when": when, "runs": raw}, indent=1, default=str))
    print(f"wrote {args.out / 'scenarios.md'}")


if __name__ == "__main__":
    main()
