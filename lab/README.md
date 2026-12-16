# Concurrency lab

`bidding_war.py` fires many bidders at the same moment and then runs the anomaly detector (`auction_pkg.check_invariants()`). It is the harness the other strategies (optimistic, Serializable with retry) and the live panel will plug into.

## Setup (once)

```
pip install -r requirements.txt
.\db\rebuild.ps1                          # or: bash db/rebuild.sh
python db/seed/generate_bulk.py           # the lab needs bidders with money
```

## Runs to try

| Command | What you should see |
| --- | --- |
| `python lab/bidding_war.py --mode naive --bidders 40 --delay 0.05` | Lost updates: the stored high bid is below the best bid; holds out of sync |
| `python lab/bidding_war.py --mode safe --bidders 40` | 0 violations |
| `python lab/bidding_war.py --mode naive --scenario crossing --bidders 20 --delay 0.05` | Deadlocks, one per pair, each costing about 1 s (`deadlock_timeout`) |
| `python lab/bidding_war.py --mode safe --scenario crossing --bidders 20` | No deadlocks: wallets are locked lowest id first |
| `python lab/bidding_war.py --mode safe --isolation serializable --bidders 40` | 0 violations, but many serialization failures and retries |

Options: `--bidders`, `--auctions`, `--rounds`, `--isolation read_committed|repeatable_read|serializable`, `--delay` (naive only: widens the race window with `pg_sleep`), `--retries`, `--seed`, `--json results/run.json` (for charts).

## How it works

- Each run creates fresh auctions and picks bidders that are not already caught in a violation, so the report only shows what this run did.
- One thread and one connection per bidder (keep `--bidders` below about 90; PostgreSQL allows 100 connections).
- Every round, all threads read the price, wait at a `threading.Barrier`, then call `place_bid` together. Without the barrier the threads start a few ms apart and rarely collide.
- Deadlocks and serialization failures roll back the bid's transaction. The failure is written to `audit_log` (action `lab_error`) in a separate transaction, then the bid is retried with a short random back-off.

## Example results (PostgreSQL 16, 2026-12-16, cloud container)

| Run | Violations | Deadlocks | Notes |
| --- | --- | --- | --- |
| naive, crowd, 40 bidders, delay 0.05 | 143 to 161 | 0 to 5 | stored high bid below the best bid |
| safe, crowd, 40 bidders | 0 | 0 | |
| naive, crossing, 20 bidders, delay 0.05 | 0 | 10 | every pair deadlocked; p50 1.19 s |
| safe, crossing, 20 bidders | 0 | 0 | p50 49 ms |
| safe, serializable, 40 bidders | 0 | 0 | 292 serialization failures, all retried |

Numbers on your own machine will differ; the pattern should not.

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
python lab/regression.py           # about 20 s
```

Rebuilds a scratch database (`auction_test`, never `auction_db`) and runs the SQL smoke test, the invariant check, the bulk generator, the API tests, five lab runs (naive must show anomalies and deadlocks, safe must show none), the query lab and the UI build. With `--pgdata` (and the same `--pg-ctl` / `--crash-start-cmd` options as above) it also runs the crash-recovery test as step 9; without it, step 9 is skipped because it restarts the server. Run it after every change; the exit code is 0 only if nothing failed.
