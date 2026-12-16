# Concurrency lab

`bidding_war.py` fires many bidders at the same moment and then runs the anomaly detector (`auction_pkg.check_invariants()`). It reproduces each failure from the brief (section 8) with the naive procedures and shows it disappear with each fix. `benchmark.py` then compares the strategies and isolation levels under the same load. The UI's Bidding-war lab page runs the same code.

## Setup (once)

```
pip install -r requirements.txt
.\db\rebuild.ps1                          # or: bash db/rebuild.sh
python db/seed/generate_bulk.py           # the lab needs bidders with money
```

## Strategies (`--mode`)

| Mode | Procedure | How it stays correct |
| --- | --- | --- |
| `naive` | `place_bid_naive`, `set_max_bid_naive` | It doesn't: no locks, deliberate bugs (kept for the demo) |
| `safe` | `place_bid`, `set_max_bid` | Pessimistic: `SELECT ... FOR UPDATE` on the auction row, wallets locked lowest id first |
| `optimistic` | `place_bid_optimistic` | Reads without a lock, checks the row's `version` before writing, retries on `version_conflict` |

"Serializable with retry" is `--mode naive --isolation serializable`: no locks in the code, PostgreSQL aborts the conflicting transaction and the harness retries it.

## Failures and their fixes (`--scenario`)

| Failure | Show it | Fix | What you should see |
| --- | --- | --- | --- |
| Lost update | `--mode naive --bidders 40 --delay 0.05` | `--mode safe` (or `optimistic --delay 0.02`, or `naive --isolation serializable`) | naive: stored high bid below the best bid, holds out of sync; fixes: 0 violations |
| Deadlock | `--mode naive --scenario crossing --bidders 20 --delay 0.05` | `--mode safe --scenario crossing` | naive: one deadlock per pair, about 1 s each; safe: none |
| Write skew | `--mode naive --scenario write_skew --bidders 20 --delay 0.05` | `--mode safe --scenario write_skew` | naive: both balance checks pass and only the `CHECK (held_amount <= balance)` constraint stops the second bid (an error); safe: a clean `insufficient_funds` |
| Closing race | `--mode naive --scenario closing_race --bidders 20 --delay 0.1` | `--mode safe --scenario closing_race` | naive: bids stored after `close_auction` ran (`no_bid_after_close`); safe: bids either beat the close or get `auction_closed` |
| Double extension | `--mode naive --scenario double_extension --bidders 20 --delay 0.05` | `--mode safe --scenario double_extension` | naive: the deadline moves 30 s per bid (`deadline_not_stacked`); safe: at most 30 s after the last bid |
| Proxy-bid race | `--mode naive --scenario proxy_race --bidders 20 --delay 0.05` | `--mode safe --scenario proxy_race` | naive: some auctions led by the LOWER maximum, equal bids; safe: the higher maximum leads at one increment above the other |

`python lab/scenario_report.py` runs every row of this table (unsafe run, then the fix) and writes [docs/results/scenarios.md](../docs/results/scenarios.md).

Options: `--bidders`, `--auctions` and `--rounds` (crowd only), `--isolation read_committed|repeatable_read|serializable`, `--delay` (naive and optimistic: widens the race window with `pg_sleep`), `--retries`, `--seed`, `--json results/run.json`. Each run prints throughput, p50/p95 latency, lock-wait time, outcomes, scenario findings and the invariant check.

## How it works

- Each run creates fresh auctions and picks bidders that are not already caught in a violation, so the report only shows what this run did.
- One thread and one connection per bidder (keep `--bidders` below about 90; PostgreSQL allows 100 connections).
- Every round, all threads read the price, wait at a `threading.Barrier`, then call the procedure together. Without the barrier the threads start a few ms apart and rarely collide.
- Deadlocks and serialization failures roll back the bid's transaction. The failure is written to `audit_log` (action `lab_error`) in a separate transaction, then the bid is retried with a short random back-off. The optimistic `version_conflict` is a normal status (the procedure already logged it) and is retried the same way, with a fresh look at the price.
- Lock wait is measured by sampling `pg_stat_activity` every 10 ms (sessions waiting for a lock x 10 ms).

## Benchmark

```
python lab/benchmark.py                 # 3 measured runs per configuration + 1 warm-up, under a minute
python lab/benchmark.py --runs 5 --bidders 40
```

Runs the crowd scenario with the same load for every combination of strategy (naive, pessimistic, optimistic) and isolation level (Read Committed, Repeatable Read, Serializable), with no artificial delay. One warm-up run per configuration is discarded; the measured runs are interleaved so that drift hits every configuration equally. Writes `docs/results/benchmark_report.md` (table, charts, observations), `benchmark.json` and three SVG charts. See the [latest report](../docs/results/benchmark_report.md).

## Query lab (indexing phase)

```
python lab/query_lab.py            # about 10 s on the full bulk data
```

Writes `docs/results/indexing_report.md` (and `.json`):

1. The four key queries with and without their index (`EXPLAIN (ANALYZE, BUFFERS)`), plus partial vs full index size.
2. `CLUSTER bids` by auction: pages touched before and after.
3. Two leaderboard joins forced to nested loop, hash join and merge join, next to the textbook cost formulas.
4. Insert speed with 0, 1 and 3 indexes.

Every experiment runs in a transaction that is rolled back (PostgreSQL can roll back `DROP INDEX` and `CLUSTER`), so the database is unchanged afterwards. It locks the tables while it runs, so don't run it during a demo.

## Crash-recovery test

`crash_test.py` crashes PostgreSQL in the middle of auction closing, restarts it and checks that nothing was lost or half done.

**It stops the whole PostgreSQL server** with an immediate shutdown (no checkpoint, like a power cut). Committed data is safe, but every open session is cut off, so don't run it while the API or a demo is using the server. It works on the scratch database `auction_test` by default (create it with `python lab/regression.py` first, or set `DATABASE_URL`).

On Windows, PostgreSQL usually runs as a service. Open PowerShell **as Administrator** in the project folder (check the service name with `Get-Service postgresql*`):

```
$env:PGUSER = "postgres"; $env:PGPASSWORD = "<your password>"
python lab/crash_test.py --report `
  --pg-ctl "C:\Program Files\PostgreSQL\16\bin\pg_ctl.exe" `
  --pgdata "C:\Program Files\PostgreSQL\16\data" `
  --start-cmd "net start postgresql-x64-16"
```

On Linux or macOS with your own cluster: `python lab/crash_test.py --pgdata /path/to/data --report`.

What happens:

1. Setup: fresh users, 60 auctions with bids whose deadline has passed, one "stuck" auction and three open ones.
2. Three workers start. The closer closes the 60 auctions one by one and records each close the server acknowledged. The stuck worker runs `close_auction` inside a transaction and never commits, so a close is guaranteed to be half done at the crash. The bidder keeps bidding on the open auctions.
3. Once 30 closes are acknowledged: `pg_ctl stop -m immediate`. Then the server is started again and replays its WAL.
4. Checks:

| Check | What it proves |
| --- | --- |
| durability: acknowledged closes / bids | Every commit the client was told about survived (the WAL was flushed before the acknowledgement) |
| atomicity: uncommitted close rolled back | The stuck close (holds released, money moved, status changed, audit row) left no trace: the auction is open and the leader's hold is back |
| atomicity: close in flight at the crash | The close that was running when the server died is all or nothing |
| atomicity: no half-settled auction | No closed auction still holds money |
| invariants | `check_invariants()` finds nothing on the test's auctions and users |
| money conserved | Total balance is unchanged; `held_amount` equals the sum of holds |
| audit matches data | One close audit row per closed auction (the audit row is in the same transaction) |
| still works after recovery | The remaining auctions, the stuck one included, close normally |

`--async-commit` runs the closer with `synchronous_commit = off`: the server acknowledges a commit before its WAL reaches disk, so acknowledged closes **may** be lost in a crash (reported as a warning, never as broken data). It is the speed vs durability trade-off. `--report` writes `docs/results/crash_recovery.md` and `.json`.

## Regression

```
python lab/regression.py           # about 40 s
```

Rebuilds a scratch database (`auction_test`, never `auction_db`) and runs the SQL smoke test, the invariant check, the bulk generator, the API tests, 15 lab runs (every naive scenario must show its failure, every fix must show none), the query lab, a quick benchmark (only naive at Read Committed may break invariants) and the UI build. With `--pgdata` (and the same `--pg-ctl` / `--crash-start-cmd` options as above) it also runs the crash-recovery test as step 10; without it, step 10 is skipped because it restarts the server. Run it after every change; the exit code is 0 only if nothing failed.
