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

## Regression

```
python lab/regression.py           # about 20 s
```

Rebuilds a scratch database (`auction_test`, never `auction_db`) and runs the SQL smoke test, the invariant check, the bulk generator, the API tests, five lab runs (naive must show anomalies and deadlocks, safe must show none), the query lab and the UI build. Run it after every change; the exit code is 0 only if nothing failed.
