# Database concepts used in step 1

Short notes on each idea the `db/` files use, and where to find it. The SQL files carry the same notes as comments.

## Data model

**Schema as a package.** PostgreSQL has no PL/SQL packages. All procedures live in the `auction_pkg` schema, called as `auction_pkg.place_bid(...)`, which is the PostgreSQL equivalent. (`schema/01_types.sql`)

**Enum types.** `user_role`, `item_type` and `auction_status` only accept their listed values. (`schema/01_types.sql`)

**Composite type (object-relational model).** `item_details(condition, weight_kg, dimensions)` is a user-defined type stored in one column: `SELECT (details).condition FROM items`. `bid_result` is another composite type, used as the return value of the bid procedures. (`schema/01_types.sql`)

**Subtype hierarchy (object-oriented model).** `items` is the base table; `electronics_items`, `vehicle_items` and `collectible_items` share its id one-to-one and add their own columns. Each subtype table references `items(id, item_type)` and fixes its own `item_type` with a CHECK, so a vehicle row can only point at a vehicle item. (`schema/02_tables.sql`)

**Self-referencing table.** `categories.parent_id` points at `categories.id`, giving a tree that is read with `WITH RECURSIVE`:

```sql
WITH RECURSIVE tree AS (
  SELECT id, name, 1 AS depth FROM categories WHERE name = 'Electronics'
  UNION ALL
  SELECT c.id, c.name, t.depth + 1 FROM categories c JOIN tree t ON c.parent_id = t.id
)
SELECT * FROM tree;
```

**Constraints.** CHECK (one-row rules such as `held_amount <= balance`), FOREIGN KEY, UNIQUE and PRIMARY KEY. They are the last line of defense: even a buggy procedure cannot store data that breaks them. (`schema/02_tables.sql`)

**Identity columns.** `GENERATED ALWAYS AS IDENTITY` is the standard auto-increment column.

**Nested collection (object-relational).** `auction_bid_history` returns each auction with its whole bid history inside the row, as an array of the composite type `bid_entry` (PostgreSQL's version of an Oracle nested table). `unnest()` turns it back into rows. The `bids` table stays the source of truth; the nested form is built on demand. (`schema/04_nested_history.sql`, API `GET /auctions/{id}/history`)

## Indexing

**B-tree index.** A sorted structure that finds rows without scanning the whole table. Every index also slows down writes, which matters in a bid-heavy system.

**Composite index.** `bids(auction_id, amount DESC)` returns an auction's top bids already sorted.

**Partial index.** `auctions(ends_at) WHERE status = 'open'` only indexes open auctions, so it stays small.

Foreign keys are not indexed automatically in PostgreSQL, so the file adds those indexes by hand. (`schema/03_indexes.sql`)

## Transactions and concurrency

**Transaction (ACID).** Each procedure call runs in one transaction: all of its changes commit together or none do.

**Row lock (`SELECT ... FOR UPDATE`).** `place_bid`, `set_max_bid` and `close_auction` lock the auction row first. A second caller on the same auction waits, then reads the updated row, so no one acts on a stale high bid. Different auctions still run in parallel. (`functions/04_place_bid.sql`)

**Lost update.** Two transactions read the same value and both write; the second overwrites the first. The naive version shows it: the high bid can end up lower than the best bid. (`functions/03_place_bid_naive.sql`)

**Deadlock and lock ordering.** If two transactions lock the same rows in opposite orders, each waits for the other. PostgreSQL detects it and aborts one. Locking wallets lowest user id first means the cycle can never form. (`_lock_auction_wallets` in `functions/01_internal.sql`)

**`now()` vs `clock_timestamp()`.** `now()` is frozen at the start of the transaction. `clock_timestamp()` is the real time when called. The deadline is checked with `clock_timestamp()` after the lock is taken, so a bid that waited for the lock cannot slip in after the close.

**Savepoint.** In PL/pgSQL, a `BEGIN ... EXCEPTION ... END` block is a savepoint: an error inside it undoes only that block. `place_bid` uses one so a constraint failure becomes a `rejected_constraint` status and the audit row still commits.

**Optimistic locking.** The `version` column on `auctions` and `wallets` is increased by a trigger on every update. An optimistic writer reads without a lock, remembers the version, and only writes if the row is still at that version (`WHERE version = <what I read>`); otherwise it gets `version_conflict` and retries with fresh data. Nobody waits during the read phase, but every conflict costs a retry, so it suits low contention. (`functions/09_place_bid_optimistic.sql`)

**Isolation levels and serialization failures.** At Read Committed each statement sees the latest committed data, so two transactions can both read 500 and both write (lost update). At Repeatable Read the whole transaction sees one snapshot, and PostgreSQL refuses to let it update a row that someone else changed after that snapshot: error 40001, retry. Serializable also tracks reads, so it aborts any set of transactions whose result could not come from running them one after another (it also stops write skew across different rows). That is why the naive code becomes correct at the stricter levels, at the price of aborts and retries. (`lab/benchmark.py`)

**Write skew.** Two transactions read the same data, each makes a decision that is fine on its own, and they write different things: together they break a rule. Here, two bids by the same user on two auctions each pass the free-balance check. Locking the wallet row before the check (or Serializable) prevents it; the `CHECK (held_amount <= balance)` constraint is the last line of defense.

**MVCC.** PostgreSQL keeps old row versions so readers never block writers. That is why the naive version's plain `SELECT` reads an old value without waiting, and why an explicit lock is needed.

## Procedural SQL

**Function vs procedure.** A function returns a value, is called with `SELECT`, and runs inside the caller's transaction. A procedure is called with `CALL`, returns values through `INOUT` parameters, and may `COMMIT` partway through. The rules live in functions; the `sp_*` procedures (`sp_place_bid`, `sp_close_auction`, `sp_deposit`, ...) call them and pass the result back. `close_expired_auctions` closes each auction in its own transaction and `sp_deposit_to_all_bidders` commits after every batch. (`functions/06_close_auction.sql`, `functions/11_procedures.sql`)

**Triggers.** A BEFORE trigger can change or reject the row (version bump, wallet check). An AFTER trigger sees the final row and is used for the audit log. (`triggers/`)

**Status codes instead of exceptions.** An exception would roll back the audit row too, and PostgreSQL has no autonomous transactions. So rule violations come back as a status code and the audit row commits with them.

## Anti-sniping without stacking

An accepted bid in the last `snipe_window` (10 s by default) sets `ends_at = greatest(ends_at, bid time + extend_by)` (30 s by default). It runs under the auction row lock, so two late bids are handled one after the other, and the second one only moves the deadline to 30 s after itself; it never adds 30 s on top of the first. The naive version does `ends_at = ends_at + 30 s` from a stale read, so two late bids add 60 s. There is no cap: each extension needs a bid that beats the price, so the auction ends once bidding stops. (`_maybe_extend` in `functions/01_internal.sql`)

## Bulk loading with COPY

`COPY` streams many rows in one command and is much faster than one `INSERT` per row. The bulk generator builds a consistent end state in Python, copies it into temporary tables, and inserts it with `OVERRIDING SYSTEM VALUE` (COPY cannot write identity columns). It then moves each identity sequence past the new ids with `setval`, and runs `ANALYZE` so the planner knows the new table sizes. (`seed/generate_bulk.py`)

## LISTEN / NOTIFY

`pg_notify(channel, text)` sends a message to every connection that ran `LISTEN channel`. PostgreSQL delivers it only when the sending transaction commits, and drops it on rollback. The `auctions_notify` trigger uses it, so the backend's live feed only ever shows committed bids and never has to poll. (`triggers/03_notify.sql`)

## Connection pool

Each PostgreSQL connection is a server process, and the default limit is 100. The backend keeps 2 to 20 connections open and lends one to each request, instead of opening a new one every time. (`backend/app/db.py`)

## Proxy bidding in one step

Each proxy bidder gets a strength: `least(max, money available)`. The strongest leads and pays one increment above the runner-up, capped at their own strength; ties go to the earlier proxy. After one step nobody can beat the leader, so there is no trigger ping-pong. (`_resolve_proxies` in `functions/01_internal.sql`)

## WAL and crash recovery

PostgreSQL writes every change to the write-ahead log (WAL) before it changes a data page, and at COMMIT it flushes the WAL to disk before telling the client "committed". Data pages can stay in memory for minutes. After a crash (an immediate shutdown skips the final checkpoint), the server replays the WAL from the last checkpoint (REDO), so every acknowledged commit comes back (durability). Changes of a transaction that never committed are replayed too, but its transaction id is not marked committed, so MVCC treats those rows as invisible: no UNDO pass is needed (atomicity). With `synchronous_commit = off` the acknowledgement comes before the flush: faster, but the last few acknowledged commits can be lost, never half applied. (`lab/crash_test.py`)
