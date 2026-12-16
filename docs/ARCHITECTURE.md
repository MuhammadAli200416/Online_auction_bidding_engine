# Architecture

The database is the source of truth. Every bidding rule lives in PostgreSQL (PL/pgSQL procedures in the `auction_pkg` schema, triggers and constraints). The backend only calls procedures and passes their status codes on; the UI only shows what the backend returns. The lab scripts talk to the database directly, through the same procedures.

![Architecture](diagrams/architecture.png)

## Components

```mermaid
flowchart TB
    subgraph Browser["Browser (React + Vite)"]
        UI1["Auctions and live auction page"]
        UI2["Seller dashboard"]
        UI3["Admin: audit, holds, invariants"]
        UI4["Bidding-war lab + live panel"]
    end

    subgraph API["FastAPI backend"]
        R1["/auctions, /users<br/>call procedures only"]
        R2["/admin<br/>audit, invariants, close-expired"]
        R3["/lab/runs<br/>simulator in a background thread"]
        R4["/stream<br/>Server-Sent Events"]
        POOL[("psycopg_pool<br/>2 to 20 connections")]
        LISTEN["LISTEN thread"]
    end

    subgraph PG["PostgreSQL 14+"]
        PKG["auction_pkg procedures<br/>place_bid (safe, naive, optimistic)<br/>set_max_bid, close_auction<br/>check_invariants"]
        TRG["Triggers<br/>version bump, wallet check<br/>audit log, pg_notify"]
        TBL[("Tables<br/>users, wallets, holds, categories<br/>items + subtypes, auctions<br/>proxy_bids, bids, audit_log")]
        WAL[("WAL")]
    end

    subgraph LAB["lab/ (Python scripts)"]
        L1["bidding_war.py<br/>6 failure scenarios"]
        L2["benchmark.py<br/>strategies x isolation"]
        L3["query_lab.py<br/>EXPLAIN, CLUSTER, joins"]
        L4["crash_test.py<br/>immediate shutdown + checks"]
        L5["regression.py<br/>everything, after every change"]
    end

    Browser -- "HTTP JSON via /api proxy" --> R1 & R2 & R3
    R4 -- "SSE: bids, deadlines, panel" --> Browser
    R1 & R2 --> POOL --> PKG
    R3 --> L1
    PKG --> TBL
    TBL --> TRG
    TRG -- "NOTIFY auction_events" --> LISTEN --> R4
    TBL --> WAL
    L1 & L2 & L3 & L4 --> PKG
    L5 --> L1 & L2 & L3 & L4
```

| Layer | Folder | Job |
| --- | --- | --- |
| Database | `db/` | Schema, constraints, indexes, the `auction_pkg` procedures (the PostgreSQL stand-in for a PL/SQL package), triggers, seed data and the rebuild scripts |
| Backend | `backend/` | Maps HTTP to procedure calls; retries deadlocks and serialization failures and logs each one in its own transaction; turns `pg_notify` events into Server-Sent Events |
| UI | `ui/` | Pages for bidders, sellers and the admin, plus the bidding-war lab with its live concurrency panel |
| Lab | `lab/` | Reproduces every concurrency failure, measures the strategies, tests indexing and crash recovery |

## One bid, end to end

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant A as FastAPI
    participant P as place_bid (PL/pgSQL)
    participant D as Tables
    participant T as Triggers
    participant L as LISTEN thread

    B->>A: POST /auctions/42/bids {bidder, amount}
    A->>P: SELECT auction_pkg.place_bid(42, bidder, amount)
    P->>D: SELECT ... FROM auctions WHERE id = 42 FOR UPDATE
    Note over P,D: other bidders on auction 42 wait here
    P->>P: deadline (clock_timestamp), increment, seller, leader
    P->>D: lock wallets, lowest user id first, then check free balance
    P->>D: move hold, insert bid, set leader
    P->>P: resolve proxy bids (one step), anti-sniping
    D-->>T: version bump, audit row, pg_notify('auction_events')
    P-->>A: status code (accepted, too_low, auction_closed, ...)
    A-->>B: 200 / 409 / 422 with the status
    Note over A,D: deadlock or serialization failure: rollback, log in a separate transaction, retry
    T-->>L: notification delivered after COMMIT
    L-->>B: SSE event "new_high_bid" to every open auction page
```

A rejected bid is not an error: `place_bid` writes the audit row and returns a status code, so the rejection is recorded. Only deadlocks (40P01) and serialization failures (40001) abort the transaction; the backend and the lab log those in a separate transaction and retry.

## Concurrency control at a glance

| Shared thing | Protected by | Failure it prevents |
| --- | --- | --- |
| Auction row (price, leader, deadline, status) | `SELECT ... FOR UPDATE` in `place_bid`, `set_max_bid`, `close_auction` | Lost update, closing race, double extension, proxy race |
| Wallet rows | Locked lowest user id first, free balance read after the lock | Deadlock, write skew (overspending) |
| Deadline | `clock_timestamp()` read after the row lock | Bid accepted after the close |
| Anti-sniping | `greatest(ends_at, bid time + extend_by)` under the row lock | Stacked extensions |
| Money totals | `CHECK (balance >= 0)`, `CHECK (held_amount <= balance)` | Last line of defense if a procedure is wrong |
| Alternatives measured | `place_bid_optimistic` (version check), naive code at Repeatable Read / Serializable with retry | See `docs/results/benchmark_report.md` |

See also: [ER diagram](ER_DIAGRAM.md), [database concepts](DB_CONCEPTS.md), [results summary](RESULTS_SUMMARY.md), [demo script](DEMO_SCRIPT.md).
