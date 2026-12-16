# Concurrency failures and their fixes

Run 2026-12-16 13:50 UTC with `python lab/scenario_report.py`. Each line is one bidding war: all bidders wait at a barrier and fire at the same instant; the naive runs add a short `pg_sleep` between read and write to widen the race window. Violations are rows from `auction_pkg.check_invariants()` on the run's own auctions and bidders.

| Failure | Run | Bids | Violations | Evidence | Retries / 1000 | Gave up | p95 ms |
| --- | --- | ---: | ---: | --- | ---: | ---: | ---: |
| Lost update | naive | 200 | 161 | 1 of 1 auctions store a high bid below the best bid | 0 | 0 | 264 |
| Lost update | row locks | 200 | 0 | 0 of 1 auctions store a high bid below the best bid | 0 | 0 | 100 |
| Lost update | optimistic | 200 | 0 | 0 of 4 auctions store a high bid below the best bid | 1295 | 0 | 248 |
| Lost update | naive at Serializable + retry | 200 | 0 | 0 of 1 auctions store a high bid below the best bid | 990 | 0 | 205 |
| Deadlock | naive | 20 | 0 | 10 deadlocks, p95 1211 ms | 500 | 0 | 1211 |
| Deadlock | lock ordering | 20 | 0 | 0 deadlocks, p95 78 ms | 0 | 0 | 78 |
| Write skew | naive | 20 | 0 | 10 overspends stopped only by the CHECK constraint, 0 clean insufficient_funds | 0 | 0 | 114 |
| Write skew | wallet lock | 20 | 0 | 0 overspends stopped only by the CHECK constraint, 10 clean insufficient_funds | 0 | 0 | 63 |
| Closing race | naive | 20 | 60 | 20 bids stored after the close | 0 | 0 | 188 |
| Closing race | row lock + clock_timestamp() | 20 | 0 | 0 bids stored after the close | 0 | 0 | 70 |
| Double extension | naive | 20 | 32 | deadline 305.8 s after the last bid (extend_by 30 s), most extensions on one auction: 10 | 0 | 0 | 120 |
| Double extension | greatest() under the lock | 20 | 0 | deadline 30.0 s after the last bid (extend_by 30 s), most extensions on one auction: 1 | 0 | 0 | 57 |
| Proxy-bid race | naive | 20 | 20 | 5 auctions led by the lower maximum, 5 at the wrong price | 0 | 0 | 102 |
| Proxy-bid race | one-step resolution | 20 | 0 | 0 auctions led by the lower maximum, 0 at the wrong price | 0 | 0 | 86 |

Gave up = still conflicting after the last retry (the bid is reported as failed, nothing is half written). Optimistic control under this much contention retries a lot; see the benchmark.
