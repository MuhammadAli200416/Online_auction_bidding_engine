# Project Brief: Online Auction and Bidding Engine

Course: Advance Database Lab (AIL-401), BS(CS) 7A, Bahria University Karachi Campus
Course instructor: Miss Fasiha Ikram | Lab instructor: Sir Hassan Abbas
Proposal title: "Online Auction and Bidding Engine: A Concurrency-Safe Bidding System with Live Anomaly Analysis"
Team: Muhammad Zyan (02-134232-032), Khubaib Hassan (02-134232-083), Syed Muhammad Ali (02-134232-062).

This brief follows the submitted proposal (`ADBS_PROJECT_PROPOSAL.pdf`). Where they differ, the proposal wins, except for the decisions recorded in section 16.

---

## 1. Problem

In the last seconds of an auction, many bidders hit the same item at once. Naive systems then:

- record the wrong highest bid (a lower bid overwrites a higher one),
- accept bids after the auction has closed,
- let a bidder commit more money than they have across several auctions,
- deadlock on wallet updates,
- or declare two winners.

## 2. Solution

A database-backed auction engine where every bid, automatic bid and auction close is an ACID transaction. All auction rules (minimum increment, budget, deadline, anti-sniping extension) are enforced inside the database by PL/pgSQL procedures, triggers and constraints, using exception handling and savepoints.

A web UI demonstrates the database. Its centerpiece is a bidding-war simulator that fires hundreds of concurrent bidders, shows the anomalies in an unsafe mode, then shows them disappear with each fix, and measures the cost of each fix.

**Core principle: the database is the source of truth.** Bidding rules live in PL/pgSQL, never in Python. The backend only calls procedures and displays results.

## 3. Scope

In scope:
- PostgreSQL schema for users, wallets, holds, categories, items, auctions, bids and an audit log.
- Object-oriented model: an item subtype hierarchy (Electronics, Vehicle, Collectible) with a base `items` table and one-to-one subtype tables, plus a category tree queried with recursive CTEs.
- Bid placement, proxy bidding, anti-sniping and auction closing as PL/pgSQL procedures and triggers.
- Web UI: live auction page, seller dashboard, admin audit view, bidding-war simulator with live concurrency panel.
- Comparison of isolation levels (Read Committed, Repeatable Read, Serializable) and concurrency strategies (pessimistic locking, optimistic versioning, Serializable with retry), with benchmarks on synthetic data.
- Anomaly detection by invariant checks (section 8).
- WAL crash-recovery test: immediate shutdown during an auction close, then an invariant check after restart.
- Extension if time allows: conflict-serializability checker (precedence graph from a recorded schedule).

Out of scope:
- Real payment gateways, identity verification, multi-node distributed databases, mobile apps.

## 4. Course topic mapping

| Course topic | Where it appears |
| --- | --- |
| Object-Relational Data Model | Composite type for item details; nested bid history per auction |
| Object-Oriented Data Model | Item subtype hierarchy (base table + one-to-one subtype tables); category tree with recursive CTEs |
| File Organization and Indexing | Composite index `bids(auction_id, amount DESC)`, partial index on open auctions, `CLUSTER bids` by auction; optional time partitioning of `bids` / `audit_log` |
| Transaction Processing and Concurrency Control | place_bid, close_auction as transactions; locking, optimistic versioning, MVCC, savepoints |
| Serializability and Concurrency | Isolation-level comparison; conflict-serializability checker (extension) |
| Recovery, WAL and Crash Recovery | Immediate shutdown mid-close, restart, verify invariants |
| Query Processing | `EXPLAIN ANALYZE` before and after indexing; join-algorithm comparison against textbook cost formulas |
| PL/SQL | PL/pgSQL procedures, triggers, exception handling |

## 5. Tech stack

| Layer | Choice |
| --- | --- |
| Database | PostgreSQL 14+ with PL/pgSQL. Chosen over Oracle because the isolation comparison needs Read Committed, Repeatable Read and Serializable, and Oracle does not provide Repeatable Read. |
| Backend | Python, FastAPI, `psycopg` 3 with `psycopg_pool` (PostgreSQL's default limit is 100 connections) |
| Live updates | Server-Sent Events for the live panel and bid feed (WebSockets if two-way messaging is needed) |
| UI | React |
| Load generation | Python threads / asyncio with a barrier; optionally `pgbench`, Locust or k6 |
| Data | Python Faker. Target about 10,000 users, 50,000 items, 500,000 bids |

Note: PostgreSQL has no PL/SQL packages. Group related functions in a schema (for example `auction_pkg.place_bid(...)`) and mention in the report that this is the PostgreSQL equivalent of a package.

## 6. Database design (first draft)

| Table | Key columns | Purpose |
| --- | --- | --- |
| `users` | id, name, role (bidder / seller) | Participants |
| `wallets` | user_id, balance, held_amount, version | Funds; held_amount is reserved for the user's current leading bids |
| `holds` | user_id, auction_id, amount | Per-auction holds; sum per user equals `wallets.held_amount` |
| `categories` | id, name, parent_id | Category tree (recursive CTEs) |
| `items` | id, seller_id, category_id, item_type, title, details (composite type) | Base table of the item hierarchy |
| `electronics_items`, `vehicle_items`, `collectible_items` | item_id (PK and FK to items), subtype columns | One-to-one subtype tables |
| `auctions` | id, item_id, start_price, min_increment, current_high_bid, current_high_bidder, ends_at, status, snipe_window (default 10 s), extend_by (default 30 s), extension_count, winner_id, final_price, version | One auction per item; current leader kept on the row |
| `proxy_bids` | auction_id, bidder_id, max_amount, created_at | Stored maximums for automatic bidding |
| `bids` | id, auction_id, bidder_id, amount, is_auto, created_at | Accepted bids and auto-bids, never deleted |
| `audit_log` | id, auction_id, user_id, action, amount, outcome, reason, isolation_level, at | Every attempt (accepted or rejected) and its result |

Composite type example: `item_details(condition, weight_kg, dimensions)`.

Constraints (last line of defense):
- `CHECK (balance >= 0)`
- `CHECK (held_amount <= balance)`
- A bid must exceed the current high bid by at least `min_increment`
- One winner per auction
- `CHECK (extend_by > 0)`, `CHECK (snipe_window >= 0)`

## 7. Procedures and triggers

Procedures (called by the app):

| Procedure | What it does |
| --- | --- |
| `create_auction(...)` | Insert item, subtype row and auction; validate start price, increment, closing time |
| `place_bid(auction, bidder, amount)` | Lock the auction row; check status, deadline (with `clock_timestamp()`), increment and free balance; lock wallets lowest user id first; update the leader; move the hold from the old leader to the new one; run proxy resolution and anti-sniping; log the result. All in one transaction. Returns a status code. |
| `set_max_bid(auction, bidder, max)` | Store a bidder's maximum for proxy bidding, then resolve proxy bids for that auction |
| `close_auction(auction)` | Lock the auction row, re-check `ends_at`, mark the single winner, settle funds, release other holds, reject late bids |

Write `place_bid` twice: a naive (unsafe) version for the demo, and the safe version.

Business rules:
- **Deadline:** checked against `clock_timestamp()` after the row lock is taken. `now()` is fixed at transaction start, so a bid that waited for the lock could otherwise pass after the close.
- **Wallet locking:** always lock wallet rows in a fixed order, lowest user id first, to prevent deadlocks.
- **Proxy bidding:** resolved in a single step, so two proxy bidders cannot trigger each other in a loop. The highest maximum leads and pays one increment above the runner-up's maximum (capped at its own maximum); ties go to the earlier bid.
- **Anti-sniping:** an accepted bid placed in the last `snipe_window` (default 10 seconds) moves `ends_at` to `greatest(ends_at, bid time + extend_by)` (default 30 seconds), so others always get time to respond. Both are per-auction settings. There is no cap on extensions: each one needs a bid that beats the current price, so the auction ends once bidding stops. Concurrent late bids are serialized by the auction row lock, and the new deadline is never added to the old one, so simultaneous bids cannot stack.
- **Rejections:** `place_bid` catches rule violations, logs them and returns a status code instead of raising, so the audit row is committed. Savepoints isolate the parts that may fail.
- **Deadlocks and serialization failures** abort the whole transaction, and PostgreSQL has no autonomous transactions, so the backend logs them in a separate transaction before retrying.

Triggers (fire automatically, inside the same transaction):

| Trigger | Fires on | What it does |
| --- | --- | --- |
| Audit logging | After insert/update on `bids`, `auctions`, `wallets` | Writes a row to `audit_log` with `clock_timestamp()` |
| Wallet consistency | Before update on `wallets` | Rejects held_amount > balance |

Proxy resolution and anti-sniping run inside `place_bid` (after the row lock) rather than as independent triggers, so they cannot race or recurse.

Safe `place_bid` core idea:

```sql
SELECT current_high_bid, min_increment, ends_at, status
FROM auctions WHERE id = p_auction
FOR UPDATE;  -- only one bidder at a time past this line

IF clock_timestamp() >= ends_at OR status <> 'open' THEN
  -- log 'closed' and RETURN status code
END IF;
IF p_amount < current_high_bid + min_increment THEN
  -- log 'too_low' and RETURN status code
END IF;
-- then: lock wallets (lowest user id first), check free balance,
-- update leader, move hold, insert into bids, proxy resolution, anti-sniping
```

## 8. Concurrency lab (the heart of the project)

Controls: isolation level (Read Committed, Repeatable Read, Serializable), strategy (unsafe, pessimistic `SELECT ... FOR UPDATE`, optimistic `version` column with retry, Serializable with automatic retry), number of bidders.

Failures to reproduce, then fix:

| Failure | Auction example | Fix |
| --- | --- | --- |
| Lost update | Two bidders read high = 500; the lower bid overwrites the higher | `FOR UPDATE` on the auction row, or conditional update |
| Write skew | One bidder places two concurrent bids on different auctions; each passes a balance check against per-auction holds | Serializable with retry, or lock the wallet row |
| Deadlock | Two transactions lock each other's wallets in opposite order | Fixed lock ordering (lowest user id first), plus retry |
| Closing race | A bid and close_auction hit the auction at the deadline | Lock the row; check `ends_at` with `clock_timestamp()` and `status` inside the transaction |
| Anti-sniping double extension | Two last-second bids both extend the deadline | Extend inside the locked transaction |
| Proxy-bid race | Two auto-bidders trigger each other at once | Single-step resolution per auction under the row lock |

Invariant checks (anomaly detectors, run after each simulation):
- One winner per auction
- No bid accepted after close
- Holds equal the leading bids
- Bid amounts strictly increasing per auction

Making races reproducible: use a barrier so all threads fire at the same instant, and add a short artificial delay (`pg_sleep`) between read and write in the naive version.

Live panel shows: invariant violations (wrong winners, late bids, overspent wallets), lock waits (from `pg_locks`, `pg_stat_activity`), deadlocks, retries, throughput, latency. Streamed to the UI over SSE.

## 9. Benchmarking and query optimization

Benchmark each strategy under identical load (same data, same bidder count, warm-up first, several runs averaged, change one thing at a time):

| Metric | Target / meaning |
| --- | --- |
| Invariant violations | 0 in safe modes |
| Throughput | Bids per second |
| p95 latency | 95% of bids finish faster than this |
| Retries, aborts, deadlocks | Per 1,000 bids |
| Lock wait time | From `pg_locks` / `pg_stat_activity` |

Query optimization with `EXPLAIN ANALYZE` (before and after), on about 500,000 bids:

| Query | Index / technique |
| --- | --- |
| Top bids for an auction | Composite `bids(auction_id, amount DESC)`; `CLUSTER bids` by auction |
| Auctions ending soon | Partial index on `auctions(ends_at) WHERE status = 'open'` |
| A user's bid history | `bids(bidder_id, created_at)` |
| Audit log for one auction | `audit_log(auction_id, at)` |

Join-algorithm comparison: run leaderboard queries with nested loop, hash join and merge join (toggling `enable_*` planner settings) and compare measured cost with the textbook cost formulas.

Mention in the report that extra indexes slow down writes, which matters in a bid-heavy system.

## 10. Functionalities (as in the proposal)

1. User and wallet management (balance and per-auction holds)
2. Auction creation (category, item details, start price, increment, closing time)
3. Place bid (transactional, all checks, fixed wallet lock order, hold transfer)
4. Proxy bidding (single-step resolution, second-price style)
5. Anti-sniping (a bid in the last 10 seconds moves the deadline to 30 seconds after the bid, no cap; both settings per auction)
6. Auction closing (single winner, settle funds, reject late bids)
7. Audit log and history (every attempt and outcome, with reason)
8. Concurrency lab (simulator plus live panel)
9. Benchmarking and query optimization
10. Crash-recovery test, plus extension: serializability checker (precedence graph)

If time runs short, drop the serializability checker first. Keep 3, 6, 8, 9 and the crash-recovery test, which the proposal lists as in scope.

## 11. UI

- Live auction page: current high bid, countdown, bid feed, place-bid form
- Seller dashboard: create auctions, see activity and results
- Admin audit view: audit log, wallet holds, rule violations
- Bidding-war simulator and live concurrency panel (demo centerpiece)

## 12. Build plan

| Phase | Week | Work |
| --- | --- | --- |
| 1. Foundation | 1 | Repo, PostgreSQL, ER diagram, DDL with types, subtypes and constraints, Faker data generator |
| 2. Core DB logic | 2-3 | Naive then safe `place_bid`, `close_auction`, proxy and anti-sniping, triggers; test by hand in `psql` |
| 3. Concurrency lab | 3-4 | Load script with barrier; invariant checks; record anomalies; add each fix; record metrics |
| 4. Indexing | 4 | `EXPLAIN ANALYZE` before/after on key queries; clustering; join comparison |
| 5. Backend and UI | 4-5 | API calls procedures only; connection pool; SSE; pages; simulator and live panel |
| 6. Recovery and extensions | 6 | Crash test; optional serializability checker |
| 7. Polish | 7 | README, ER and architecture diagrams, screenshots, results, 5-minute demo script |

Agree on the schema in the first few days: phases 1 and 2 block everyone else.

## 13. Team split (from the proposal)

| Member | Module | Owns |
| --- | --- | --- |
| Muhammad Zyan | 1. Database design, PL/pgSQL and query optimization | Schema and ER diagram, item hierarchy and category tree, indexes and clustering, constraints, place_bid and close_auction, proxy and anti-sniping logic, audit logging, data generation, EXPLAIN analysis, join comparison |
| Khubaib Hassan | 2. Concurrency control, serializability and recovery | Isolation switching, locking and optimistic strategies, anomaly reproduction, invariant checks, benchmark scripts, crash-recovery test, serializability checker |
| Syed Muhammad Ali | 3. Application, UI and benchmarking | Backend API with connection pooling and SSE, live auction page, seller and admin views, simulator, live concurrency panel, benchmark results report and charts |

## 14. Suggested repo layout

```
Online_auction_bidding_engine/
  CLAUDE.md
  README.md
  docs/            PROJECT_BRIEF.md, ER diagram, results
  db/
    schema/        tables, types, subtypes, constraints, indexes
    functions/     place_bid (naive and safe), close_auction, create_auction, set_max_bid
    triggers/      audit, wallet consistency
    seed/          Faker data generator
  backend/         FastAPI app
  ui/              React app
  lab/             load script, benchmarks, invariant checks, crash test, serializability checker
```

## 15. Open items

None. Topic confirmed as this group's, PostgreSQL confirmed, no team lead needed, and the project name is the proposal title.

## 16. Decisions log

- 2026-12-16: Brief and CLAUDE.md aligned with the submitted proposal.
- 2026-12-16: PostgreSQL 14+ is the database (confirmed by the team); Oracle dropped.
- 2026-12-16: Project name is the proposal title; no team lead role.
- 2026-12-16: Anti-sniping resets the deadline to 30 seconds after any accepted last-30-seconds bid, capped by a configurable `max_extensions` (default 5). Replaced the same day, see below.
- 2026-12-16: UI is React with FastAPI and Server-Sent Events (Streamlit does not fit live streaming well).
- 2026-12-16: Proxy resolution and anti-sniping run inside `place_bid` under the row lock, not as separate triggers.
- 2026-12-16: Anti-sniping changed (Ali): no extension cap (`max_extensions` removed). An accepted bid in the last `snipe_window` (default 10 s) sets `ends_at = greatest(ends_at, bid time + extend_by)` (default 30 s); both are per-auction columns. The auction still ends because each extension needs a price-beating bid, and simultaneous bids cannot stack.
- 2026-12-16: Step 1 built: database layer in `db/` (schema, procedures, triggers, demo seed, smoke test, rebuild scripts).
- 2026-12-16: Step 2 built: Faker bulk generator (`db/seed/generate_bulk.py`, loads a consistent end state with COPY) and the bidding-war harness (`lab/bidding_war.py`: barrier, naive vs safe, crowd and crossing scenarios, invariant check, metrics, JSON output).
- 2026-12-16: Step 3 built: FastAPI backend (`backend/`): sync psycopg + ConnectionPool (works on Windows), endpoints only call procedures, deadlock/serialization retry logged as `api_error` in a separate transaction, live feed via LISTEN/NOTIFY (`auctions_notify` trigger) to SSE, concurrency panel stream. Added `create_user`, `deposit`, `withdraw` procedures.
- 2026-12-16: Step 4 built: React UI (`ui/`, Vite, plain CSS, no chart library): auction list and live auction page, seller dashboard, admin audit/invariants/holds, bidding-war lab with live panel. The simulator runs server-side (`POST /lab/runs` reuses `lab/bidding_war.run_war`), because a browser cannot open dozens of concurrent connections.
- 2026-12-16: Step 5 built: `lab/query_lab.py` (indexes on/off with EXPLAIN ANALYZE, CLUSTER, forced join algorithms vs textbook formulas, index write cost; all inside rolled-back transactions) with results in `docs/results/indexing_report.md`. Bulk bids now stored in arrival order. `lab/regression.py` runs the full regression (rebuild, smoke test, invariants, bulk, API tests, lab, query lab, UI build) and is rerun after every step.
- 2026-12-16: Step 6 built: `lab/crash_test.py` (immediate shutdown while auctions close, one close left uncommitted on purpose, restart, then durability, atomicity, invariant, money and audit checks; `--async-commit` shows the `synchronous_commit = off` trade-off). Optional step 9 of the regression. Results in `docs/results/crash_recovery.md`.
- 2026-12-16: Step 7 built: `place_bid_optimistic` (version check before writing, `version_conflict` status, retried by the caller) and `set_max_bid_naive`; new invariant `deadline_not_stacked`; naive `place_bid` now also rejects a leader rebidding (a logic bug, not a concurrency one, that showed up under Serializable). Lab: optimistic mode and the scenarios write_skew, closing_race, double_extension, proxy_race. `lab/benchmark.py`: 3 strategies x 3 isolation levels, warm-up + 3 interleaved runs, report and SVG charts in `docs/results/benchmark_report.md`. Simulator page has presets for every failure and fix.
- 2026-12-16: Step 8 (polish): `docs/ARCHITECTURE.md` with component and bid-sequence diagrams (PNG in `docs/diagrams/`), `docs/RESULTS_SUMMARY.md` for the written report, `docs/DEMO_SCRIPT.md` (5 minutes), `lab/scenario_report.py` → `docs/results/scenarios.md`, fresh screenshots, README overview. Added the object-relational nested bid history the course mapping promised: type `bid_entry`, view `auction_bid_history` (array of composites), API `GET /auctions/{id}/history`.

## 17. CV line (fill in your own numbers)

"Eliminated wrong-winner and late-bid errors under N concurrent bidders and compared three concurrency-control strategies on throughput and retry rate."
