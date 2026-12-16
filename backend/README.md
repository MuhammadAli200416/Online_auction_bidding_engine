# Backend (FastAPI)

A thin HTTP layer over the `auction_pkg` procedures. It holds no bidding rules: every write calls one procedure and turns its status code into an HTTP status.

## Run

From the project folder (`Online_auction_bidding_engine`):

```
pip install -r requirements.txt
.\db\rebuild.ps1                              # if the database is not built yet
$env:PGPASSWORD = "your postgres password"    # or set DATABASE_URL (below)
uvicorn backend.app.main:app --reload
```

Open http://localhost:8000/docs to try every endpoint in the browser.

Settings (environment variables, all optional): `DATABASE_URL` (default `dbname=auction_db`; e.g. `host=localhost user=postgres dbname=auction_db`), `POOL_MIN` / `POOL_MAX` (2 / 20), `MAX_RETRIES` (3), `CORS_ORIGINS` (the React dev server, default ports 5173 and 3000).

## Tests

```
python -m pytest backend/tests -q
```

The 12 tests run against the real database (after a rebuild), covering every status code, holds, proxy bidding, closing and settlement, wallet rules, the isolation header, anti-sniping, the live NOTIFY event, and the invariant and panel endpoints.

## Endpoints

| Method and path | What it does |
| --- | --- |
| `GET /health` | Server version, pool stats, whether the live listener is connected |
| `GET /users?role=` / `POST /users` / `GET /users/{id}` | List, create (with opening balance), show with wallet |
| `POST /users/{id}/deposit`, `/withdraw` | `{"amount": 500}`; withdraw only touches free money |
| `GET /users/{id}/bids`, `/holds` | Bid history, money on hold |
| `GET /categories` | The category tree (recursive CTE) with paths |
| `GET /auctions?status=open&category_id=&seller_id=&sort=ending_soon` | List; the category filter includes subcategories |
| `POST /auctions` | Create item, subtype row and auction (`ends_at` or `duration_minutes`) |
| `GET /auctions/{id}` | Full detail: item, subtype, leader, seconds left, next minimum bid |
| `GET /auctions/{id}/bids` | Top bids |
| `POST /auctions/{id}/bids` | `{"bidder_id": 5, "amount": 25000}` → `place_bid` |
| `POST /auctions/{id}/max-bid` | `{"bidder_id": 5, "max_amount": 30000}` → `set_max_bid` |
| `POST /auctions/{id}/close` | `{"force": false}` → `close_auction` |
| `GET /admin/audit?auction_id=&user_id=&action=&outcome=` | Audit log, newest first |
| `GET /admin/invariants` | Anomaly detector |
| `POST /admin/close-expired` | `CALL close_expired_auctions` |
| `GET /admin/wallets` | Users with money on hold |
| `GET /admin/activity` | One snapshot of the concurrency panel |
| `POST /lab/runs` / `GET /lab/runs` / `GET /lab/runs/{id}` | Start a bidding-war run on the server (one at a time, up to 60 bidders), list runs, poll one |
| `GET /stream/auctions?auction_id=` | SSE: `new_high_bid`, `deadline_extended`, `auction_closed`, `auction_created` |
| `GET /stream/panel?interval=1&invariants_every=10` | SSE: one `panel` event per interval |

HTTP status of bid calls: 201 when the bid was recorded (`accepted` or `outbid_by_proxy`), 404 when the auction or bidder is missing, 409 when a rule said no (`too_low`, `auction_closed`, `insufficient_funds`, ...), 422 for `invalid_amount`, and 503 when deadlocks or serialization failures continued after all retries. The body is always the procedure's result: `status, auction_id, high_bid, high_bidder, ends_at, extended`.

Lab header: `X-Isolation-Level: read_committed | repeatable_read | serializable` runs that one call at that isolation level. The level is written to `audit_log.isolation_level`.

## How it works

- **Connection pool** (`app/db.py`): `psycopg_pool.ConnectionPool` with 2 to 20 connections, shared by all requests. The endpoints are plain `def` functions, so FastAPI runs them in worker threads. That keeps psycopg synchronous, which works on Windows without event-loop tweaks.
- **Retry and logging** (`db.call`): a deadlock (`40P01`) or serialization failure (`40001`) rolls the whole transaction back. The API logs it to `audit_log` as `api_error` in a separate transaction, waits a few milliseconds, and retries (3 times by default).
- **Live events** (`app/events.py`): the `auctions_notify` trigger sends `pg_notify('auction_events', ...)`, which PostgreSQL delivers only on commit. One background thread listens and copies each event to every open SSE stream, so the feed never shows a bid that was rolled back.
- **Concurrency panel** (`routes/admin.py`, `panel_snapshot`): each tick reads new audit rows since the last tick (bids per second and outcomes), deadlocks and rollbacks from `pg_stat_database`, sessions waiting on a lock from `pg_stat_activity`, pool stats, API latency (p50 and p95) and retries. The invariant check runs every N ticks, because it reads every bid (about 1 s on 500k bids).

Browser side:

```js
const feed = new EventSource("http://localhost:8000/stream/auctions?auction_id=7");
feed.addEventListener("new_high_bid", e => update(JSON.parse(e.data)));
const panel = new EventSource("http://localhost:8000/stream/panel");
panel.addEventListener("panel", e => render(JSON.parse(e.data)));
```
