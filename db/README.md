# Database layer

Everything the database needs is in this folder, and the whole database can be rebuilt from it at any time.

## Rebuild from scratch

Needs PostgreSQL 14 or newer, with `psql` on your PATH.

Windows (PowerShell, from the project folder):

```powershell
$env:PGPASSWORD = "your postgres password"
.\db\rebuild.ps1 -RunTests
```

Linux / macOS / Git Bash:

```bash
RUN_TESTS=1 bash db/rebuild.sh
```

This drops `auction_db`, creates it again, runs `rebuild.sql` (schema, triggers, functions, demo seed), prints the invariant check (expect 0 rows), and runs the smoke test (expect `smoke test: all checks passed`). Use `-SkipSeed` / `SKIP_SEED=1` for empty tables.

When you add a SQL file, add it to `rebuild.sql` in the right order.

## Files

| File | What it holds |
| --- | --- |
| `schema/01_types.sql` | `auction_pkg` schema, enums, `item_details` composite type, `bid_result` return type |
| `schema/02_tables.sql` | All tables and constraints, including the item subtype tables, `holds`, `proxy_bids`, anti-sniping settings on `auctions` |
| `schema/03_indexes.sql` | Composite, partial and foreign-key indexes |
| `schema/04_nested_history.sql` | Type `bid_entry` and view `auction_bid_history`: each auction with its bid history nested as an array (object-relational) |
| `triggers/01_version_and_wallet.sql` | Version bump (optimistic locking) and wallet consistency |
| `triggers/02_audit.sql` | Row-change audit on `bids`, `auctions`, `wallets` |
| `functions/01_internal.sql` | Helpers: wallet locking in id order, hold transfer, one-step proxy resolution, anti-sniping |
| `functions/02_create_auction.sql` | Item + subtype row + auction in one transaction |
| `functions/03_place_bid_naive.sql` | The unsafe version, kept for the concurrency demo |
| `functions/04_place_bid.sql` | The safe version the backend calls |
| `functions/05_set_max_bid.sql` | Proxy (automatic) bidding |
| `functions/06_close_auction.sql` | `close_auction` and the `close_expired_auctions` procedure |
| `functions/07_check_invariants.sql` | Anomaly detector used by the lab |
| `functions/08_users_wallets.sql` | `create_user`, `deposit`, `withdraw` (only free money) |
| `functions/09_place_bid_optimistic.sql` | Optimistic `place_bid`: read the version, validate before writing, `version_conflict` to retry |
| `functions/10_set_max_bid_naive.sql` | The unsafe proxy bidding, kept for the proxy-race demo |
| `functions/11_procedures.sql` | Stored procedures (`CALL`): `sp_create_user`, `sp_deposit`, `sp_withdraw`, `sp_create_auction`, `sp_place_bid`, `sp_set_max_bid`, `sp_close_auction`, `sp_deposit_to_all_bidders` |
| `triggers/03_notify.sql` | `pg_notify` on committed auction changes, for the live feed |
| `seed/generate_bulk.py` | Faker bulk data (10k users, 50k items, about 500k bids) loaded with COPY; checks the invariants before committing |
| `seed/01_demo_seed.sql` | 9 users, a category tree, 6 auctions, some bids and proxies, one closed auction |
| `tests/01_smoke_test.sql` | Single-session checks of every rule; rolls back |

## Calling it from psql

```sql
SELECT * FROM auction_pkg.place_bid(1, 5, 25000);        -- auction 1, user 5, amount
SELECT * FROM auction_pkg.set_max_bid(2, 7, 170000);     -- proxy maximum
SELECT * FROM auction_pkg.close_auction(4);              -- 'not_ended' before the deadline
CALL auction_pkg.close_expired_auctions(NULL);           -- close everything past its deadline
SELECT * FROM auction_pkg.check_invariants();            -- 0 rows = no anomalies

-- the same work as stored procedures: pass NULL for each INOUT parameter
CALL auction_pkg.sp_place_bid(1, 5, 25000, NULL, NULL, NULL, NULL);  -- status, high bid, leader, deadline
CALL auction_pkg.sp_close_auction(4, NULL, NULL, NULL);              -- status, winner, final price
CALL auction_pkg.sp_deposit_to_all_bidders(500, 1000, NULL);         -- commits after every 1000 wallets
SELECT * FROM audit_log ORDER BY id DESC LIMIT 20;

-- naive version with a 50 ms race window (lab only)
SELECT * FROM auction_pkg.place_bid_naive(2, 4, 152000, 0.05);
```

Each bid call returns `(status, auction_id, high_bid, high_bidder, ends_at, extended)`.

Status codes: `accepted`, `outbid_by_proxy`, `too_low`, `insufficient_funds`, `auction_closed`, `not_started`, `seller_cannot_bid`, `already_leading`, `invalid_amount`, `bidder_not_found`, `auction_not_found`, `rejected_constraint`. `close_auction` returns `closed`, `closed_no_bids`, `not_ended`, `already_closed`, `auction_not_found` or `settlement_failed`.

## Functions and procedures

The engine has 9 procedures and the rest are functions. The rules live in the functions (`place_bid`, `close_auction`, ...), because a function can return a status code to the backend. The `sp_*` procedures in `functions/11_procedures.sql` are `CALL` entry points that call those functions and hand the result back through `INOUT` parameters, so no rule is written twice. Two procedures use what only a procedure can do, `COMMIT` partway through: `close_expired_auctions` (one transaction per auction) and `sp_deposit_to_all_bidders` (one transaction per batch).

Deadlocks (`40P01`) and serialization failures (`40001`) are not caught; they abort the transaction so the backend can log them in a separate transaction and retry.

## Bulk data

```
pip install -r requirements.txt
python db/seed/generate_bulk.py               # full size, about 20 s
python db/seed/generate_bulk.py --scale 0.1   # quick
```

Run it after a rebuild, with or without the demo seed. It uses `--dsn "dbname=auction_db"` by default, plus the usual `PGHOST` / `PGUSER` / `PGPASSWORD` variables.

## Demo seed users

| id | name | role | balance |
| --- | --- | --- | --- |
| 1 | Admin | admin | 0 |
| 2, 3 | Sara, Omar | seller | 5,000,000 |
| 4 to 8 | Ayesha, Bilal, Hina, Usman, Zara | bidder | 5,000,000 |
| 9 | Poor Bidder | bidder | 50 |
