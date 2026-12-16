"""Full regression: rebuild a scratch database and check every layer.

    python lab/regression.py                 # uses database auction_test (auction_db is not touched)
    python lab/regression.py --scale 0.2     # more bulk data
    python lab/regression.py --skip-ui       # no Node.js on this machine

Needs psql on PATH and the usual PGHOST / PGUSER / PGPASSWORD settings.
Steps, in order (a failure stops nothing; every step reports):
   1. rebuild the database from db/ with the demo seed
   2. SQL smoke test (db/tests/01_smoke_test.sql)
   3. invariant check on the demo data
   4. bulk data generator (checks the invariants itself before committing)
   5. API tests (pytest backend/tests) against this database
   6. bidding-war lab: naive runs must show the anomalies, safe runs must show none
   7. query lab, quick mode: every index must make its query faster
   8. UI: production build (npm run build), if Node.js and ui/node_modules exist
Exit code 0 only if nothing FAILED.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from lab.bidding_war import run_war  # noqa: E402

results = []


def record(step, status, detail=""):
    results.append((step, status, detail))
    mark = {"PASS": "ok  ", "FAIL": "FAIL", "WARN": "warn", "SKIP": "skip"}[status]
    print(f"[{mark}] {step}: {detail}", flush=True)


def run(cmd, env=None, cwd=ROOT):
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def psql(args, db="postgres"):
    return run(["psql", "-v", "ON_ERROR_STOP=1", "-X", "-q", "-d", db] + args)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="auction_test")
    ap.add_argument("--scale", type=float, default=0.1)
    ap.add_argument("--skip-ui", action="store_true")
    ap.add_argument("--pgdata", help="data directory: enables step 9, the crash-recovery test")
    ap.add_argument("--pg-ctl", default="pg_ctl")
    ap.add_argument("--crash-stop-cmd", help="step 9: custom command that crashes the server")
    ap.add_argument("--crash-start-cmd", help="step 9: custom command that starts it again")
    args = ap.parse_args()
    if args.db == "auction_db":
        sys.exit("pick a scratch database: the regression drops and recreates it")
    dsn = f"dbname={args.db}"
    env = {**os.environ, "DATABASE_URL": dsn, "PYTHONDONTWRITEBYTECODE": "1"}
    t0 = time.time()

    # 1. rebuild
    code, out = psql(["-c", f'DROP DATABASE IF EXISTS "{args.db}" WITH (FORCE)'])
    if code == 0:
        code, out = psql(["-c", f'CREATE DATABASE "{args.db}"'])
    if code == 0:
        code, out = psql(["-f", str(ROOT / "db" / "rebuild.sql")], db=args.db)
    record("1 rebuild database", "PASS" if code == 0 else "FAIL",
           "schema, triggers, functions, demo seed" if code == 0 else out.strip()[-300:])
    if code != 0:
        return finish(t0)

    # 2. smoke test
    code, out = psql(["-f", str(ROOT / "db" / "tests" / "01_smoke_test.sql")], db=args.db)
    ok = code == 0 and "all checks passed" in out
    record("2 SQL smoke test", "PASS" if ok else "FAIL", "all checks passed" if ok else out.strip()[-300:])

    # 3. invariants on demo data
    with psycopg.connect(dsn) as conn:
        n = conn.execute("SELECT count(*) FROM auction_pkg.check_invariants()").fetchone()[0]
    record("3 invariants (demo data)", "PASS" if n == 0 else "FAIL", f"{n} violations")

    # 4. bulk data
    code, out = run([sys.executable, str(ROOT / "db" / "seed" / "generate_bulk.py"), "--dsn", dsn,
                     "--scale", str(args.scale)], env=env)
    ok = code == 0 and "all invariants hold" in out
    record("4 bulk data generator", "PASS" if ok else "FAIL",
           out.strip().splitlines()[-1] if out.strip() else "no output")

    # 5. API tests
    code, out = run([sys.executable, "-m", "pytest", "backend/tests", "-q", "-p", "no:cacheprovider"], env=env)
    summary = next((l for l in reversed(out.splitlines()) if "passed" in l or "failed" in l or "error" in l), out[-200:])
    record("5 API tests", "PASS" if code == 0 else "FAIL", summary.strip("= "))

    # 6. lab: each naive run must show its failure, each fix must show none
    F = lambda r, k: r["findings"].get(k) or 0          # noqa: E731
    lab = [
        ("naive crowd", dict(mode="naive", bidders=30, rounds=4, delay=0.05), lambda r, v, d: v > 0),
        ("safe crowd", dict(mode="safe", bidders=30, rounds=4), None),
        ("optimistic crowd", dict(mode="optimistic", bidders=20, rounds=4, auctions=4, delay=0.01, retries=8), "retry"),
        ("naive serializable (retry)", dict(mode="naive", bidders=20, rounds=3, isolation="serializable",
                                            delay=0.02, retries=8), "retry"),
        ("naive crossing", dict(mode="naive", scenario="crossing", bidders=10, delay=0.05), lambda r, v, d: d > 0),
        ("safe crossing", dict(mode="safe", scenario="crossing", bidders=10), None),
        ("safe serializable", dict(mode="safe", bidders=20, rounds=3, isolation="serializable"), None),
        ("naive write skew", dict(mode="naive", scenario="write_skew", bidders=10, delay=0.05),
         lambda r, v, d: F(r, "overspend_stopped_by_check_constraint") > 0),
        ("safe write skew", dict(mode="safe", scenario="write_skew", bidders=10), None),
        ("naive closing race", dict(mode="naive", scenario="closing_race", bidders=10, delay=0.1),
         lambda r, v, d: F(r, "bids_after_close") > 0),
        ("safe closing race", dict(mode="safe", scenario="closing_race", bidders=10), None),
        ("naive double extension", dict(mode="naive", scenario="double_extension", bidders=20, delay=0.05),
         lambda r, v, d: F(r, "stacked_auctions") > 0),
        ("safe double extension", dict(mode="safe", scenario="double_extension", bidders=20), None),
        ("naive proxy race", dict(mode="naive", scenario="proxy_race", bidders=10, delay=0.05),
         lambda r, v, d: v + F(r, "wrong_leader") + F(r, "wrong_price") > 0),
        ("safe proxy race", dict(mode="safe", scenario="proxy_race", bidders=10), None),
    ]
    for name, params, expect in lab:
        try:
            r = run_war(dsn=dsn, seed=7, **params)
        except Exception as exc:
            record(f"6 lab: {name}", "FAIL", f"{type(exc).__name__}: {exc}")
            continue
        v, d = sum(r["violations"].values()), r["errors"].get("DeadlockDetected", 0)
        gave_up = r["statuses"].get("gave_up", 0)
        errors = r["statuses"].get("error", 0)
        found = ", ".join(f"{k} {x}" for k, x in r["findings"].items() if not isinstance(x, dict))
        detail = (f"{r['attempts']} bids, {v} violations, {d} deadlocks, {r['retries_per_1000']} retries/1000, "
                  f"p95 {r['latency_ms']['p95']} ms" + (f"; {found}" if found else ""))
        if expect is None:                       # a fix: clean, nothing failed, nothing gave up
            status = "PASS" if v == 0 and d == 0 and gave_up == 0 and errors == 0 else "FAIL"
        elif expect == "retry":                  # correct, conflicts are retried (a give-up is only a warning)
            status = "FAIL" if v or d or errors else ("WARN" if gave_up else "PASS")
            detail += f", gave up {gave_up}" if gave_up else ""
        else:                                    # a naive run: the failure must show
            status = "PASS" if expect(r, v, d) else "WARN"   # races are timing-dependent; a miss is not a bug
        record(f"6 lab: {name}", status, detail)

    # 7. query lab
    with tempfile.TemporaryDirectory() as tmp:
        code, out = run([sys.executable, str(ROOT / "lab" / "query_lab.py"), "--dsn", dsn, "--repeat", "1",
                         "--out", str(Path(tmp) / "report")], env=env)
    speedups = [l for l in out.splitlines() if l.strip().endswith("x)") and "->" in l]
    slow = [l for l in speedups if "(0." in l or "(1.0x)" in l]
    ok = code == 0 and len(speedups) == 4 and not slow
    record("7 query lab", "PASS" if ok else "FAIL",
           "; ".join(l.split("(")[-1].rstrip(")") for l in speedups) + " faster with indexes"
           if ok else out.strip()[-300:])

    # 8. benchmark, quick: one run per configuration
    with tempfile.TemporaryDirectory() as tmp:
        code, out = run([sys.executable, str(ROOT / "lab" / "benchmark.py"), "--dsn", dsn, "--runs", "1",
                         "--warmup", "0", "--bidders", "20", "--rounds", "3", "--out", tmp], env=env)
        rows = []
        if code == 0:
            data = json.loads((Path(tmp) / "benchmark.json").read_text())["results"]
            rows = [(k, v["summary"]["violations"]) for k, v in data.items()]
    bad = [k for k, x in rows if x and not k.startswith("naive|Read Committed")]
    record("8 benchmark (quick)", "PASS" if code == 0 and len(rows) == 9 and not bad else "FAIL",
           f"9 configurations, violations only in: {[k for k, x in rows if x] or 'none'}" if code == 0
           else out.strip()[-300:])

    # 9. UI build
    npm = shutil.which("npm")
    if args.skip_ui or not npm:
        record("9 UI build", "SKIP", "--skip-ui" if args.skip_ui else "npm not found")
    elif not (ROOT / "ui" / "node_modules").exists():
        record("9 UI build", "SKIP", "run `npm install` in ui/ first")
    else:
        code, out = run([npm, "run", "build"], cwd=ROOT / "ui")
        record("9 UI build", "PASS" if code == 0 else "FAIL",
               "vite build ok" if code == 0 else out.strip()[-300:])

    # 10. crash recovery (restarts the whole server, so only when asked)
    if args.pgdata or (args.crash_stop_cmd and args.crash_start_cmd):
        cmd = [sys.executable, str(ROOT / "lab" / "crash_test.py"), "--dsn", dsn, "--pg-ctl", args.pg_ctl]
        if args.pgdata:
            cmd += ["--pgdata", args.pgdata]
        if args.crash_stop_cmd:
            cmd += ["--stop-cmd", args.crash_stop_cmd, "--start-cmd", args.crash_start_cmd]
        code, out = run(cmd, env=env)
        tail = [l for l in out.splitlines() if "checks passed" in l or l.startswith("[FAIL")]
        record("10 crash recovery", "PASS" if code == 0 else "FAIL",
               "; ".join(tail) if tail else out.strip()[-300:])
    else:
        record("10 crash recovery", "SKIP", "give --pgdata to run it (it restarts the server)")

    return finish(t0)


def finish(t0):
    counts = {s: sum(1 for r in results if r[1] == s) for s in ("PASS", "WARN", "FAIL", "SKIP")}
    print(f"\n{counts['PASS']} passed, {counts['WARN']} warnings, {counts['FAIL']} failed, "
          f"{counts['SKIP']} skipped in {time.time() - t0:.0f} s")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    sys.exit(main())
