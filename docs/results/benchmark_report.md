# Benchmark: concurrency strategies and isolation levels

Run 2026-12-16 10:49 UTC with `python lab/benchmark.py --runs 3 --bidders 30 --auctions 3 --rounds 5`.

Load for every configuration: 30 bidders, 5 rounds each, on 3 fresh auctions; in every round all bidders fire at the same instant (barrier). 1 warm-up run per configuration (discarded), then 3 measured runs, interleaved. Retries: up to 5 per bid. Numbers are means over the measured runs (± standard deviation where shown).

| Strategy | Isolation | Violations | Throughput (bids/s) | p50 ms | p95 ms | Retries / 1000 | Aborts / 1000 | Gave up | Lock wait ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| naive | Read Committed | 129.0 | 479 ± 51 | 32 | 62 ± 5 | 0 | 0 | 0.0 | 953 |
| naive | Repeatable Read | 0.0 | 310 ± 26 | 49 | 90 ± 12 | 622 | 622 | 0.0 | 310 |
| naive (= Serializable with retry) | Serializable | 0.0 | 293 ± 22 | 51 | 90 ± 13 | 640 | 640 | 0.0 | 290 |
| pessimistic | Read Committed | 0.0 | 533 ± 47 | 28 | 53 ± 5 | 0 | 0 | 0.0 | 2067 |
| pessimistic | Repeatable Read | 0.0 | 227 ± 8 | 72 | 121 ± 1 | 1073 | 1073 | 0.0 | 1153 |
| pessimistic | Serializable | 0.0 | 192 ± 9 | 83 | 159 ± 23 | 1140 | 1140 | 0.0 | 1350 |
| optimistic | Read Committed | 0.0 | 241 ± 35 | 35 | 129 ± 12 | 753 | 0 | 0.7 | 1147 |
| optimistic | Repeatable Read | 0.0 | 265 ± 27 | 60 | 101 ± 12 | 718 | 718 | 0.0 | 673 |
| optimistic | Serializable | 0.0 | 217 ± 16 | 54 | 142 ± 9 | 809 | 809 | 0.0 | 550 |

Violations = rows from `auction_pkg.check_invariants()` on the run's auctions and bidders. Retries count deadlocks, serialization failures and optimistic version conflicts. Aborts are the transactions PostgreSQL rolled back (deadlock or serialization failure). Lock wait = sessions waiting for a lock, sampled every 10 ms.

![Throughput](benchmark_throughput.svg)

![p95 latency](benchmark_p95.svg)

![Retries](benchmark_retries.svg)

## What the numbers show

- **naive at Read Committed** is the only configuration with violations (129 per run on average): lost updates, because nothing stops two bidders from acting on the same old price.
- **The same naive code at Repeatable Read / Serializable**: 0 / 0 violations, 622 / 640 aborts per 1,000 bids. PostgreSQL refuses to let a transaction overwrite a row that changed after its snapshot was taken: it fails with a serialization error and the harness retries it. That is "Serializable with retry": correct without a single lock in the code, paid for in aborts. In this load every conflict is two writes to the same row, which Repeatable Read already catches; Serializable also catches read/write conflicts (write skew across different rows).
- Highest throughput with 0 violations: **pessimistic at Read Committed**, 533 bids/s.
- **pessimistic vs optimistic at Read Committed**: p95 53 ms vs 129 ms; lock wait 2067 ms vs 1147 ms; retries per 1,000 0 vs 753. Pessimistic bidders queue for the row lock; optimistic bidders do not queue while reading but redo the work after a conflict.  the retries cost more than the waiting saves.
- Stricter isolation adds aborts and retries even for the locking strategies, because PostgreSQL cannot know that the row lock already made the transactions safe.
