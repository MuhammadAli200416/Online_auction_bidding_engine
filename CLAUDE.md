# Online Auction and Bidding Engine

University course project (Advance Database Lab, AIL-401). A PostgreSQL-backed auction engine that stays correct when many users bid at the same time, plus a web UI and a concurrency lab that demonstrates it.

Full project context, design and plan: @docs/PROJECT_BRIEF.md
The submitted proposal (`../ADBS_PROJECT_PROPOSAL.pdf`) is the final word on scope. The brief follows it.

## Stack
- PostgreSQL 14+ with PL/pgSQL. Not Oracle: Oracle lacks Repeatable Read, which the isolation comparison needs.
- Python backend: FastAPI + psycopg 3 + psycopg_pool (connection pool, since PostgreSQL allows 100 connections by default)
- Live panel streamed to the UI with Server-Sent Events (or WebSockets)
- UI: React
- Test data: Python Faker

## Rules
- All bidding rules live in the database (procedures, triggers, constraints). The backend only calls procedures and shows results. Never move bid logic into Python.
- Keep a naive (unsafe) and a safe version of `place_bid` (and of `set_max_bid`), plus the optimistic `place_bid_optimistic`; the naive ones exist on purpose for the concurrency demo.
- Use `clock_timestamp()`, never `now()`, for deadline checks and audit timestamps. Check the deadline only after the auction row lock is taken.
- Lock wallet rows in a fixed order (lowest user id first) to prevent deadlocks.
- `place_bid` returns a status code for rejected bids instead of raising, so the audit row commits. Only deadlocks and serialization failures are logged by the backend, in a separate transaction.
- Anti-sniping: an accepted bid in the last `auctions.snipe_window` (default 10s) sets `ends_at = greatest(ends_at, bid time + auctions.extend_by)` (default 30s). No cap on extensions.
- Proxy bidding is resolved in one step per bid (no trigger ping-pong).
- Every SQL change goes in a file under `db/`, so the whole database can be rebuilt from scratch.
- Explain database concepts briefly when introducing them; this is a learning project.

## Commands
- Rebuild the database: `.\db\rebuild.ps1 -RunTests` (or `RUN_TESTS=1 bash db/rebuild.sh`)
- Bulk data: `python db/seed/generate_bulk.py` (add `--scale 0.1` for a quick run)
- Bidding war: `python lab/bidding_war.py --mode naive|safe|optimistic --scenario crowd|crossing|write_skew|closing_race|double_extension|proxy_race ...` (see lab/README.md)
- Failure scenarios report (each failure, then its fix): `python lab/scenario_report.py` → docs/results/scenarios.md
- Benchmark (strategies x isolation levels): `python lab/benchmark.py` → docs/results/benchmark_report.md
- Python packages: `pip install -r requirements.txt`
- Query lab (indexes, CLUSTER, joins): `python lab/query_lab.py` → docs/results/indexing_report.md
- Full regression after every change: `python lab/regression.py` (uses scratch DB auction_test; all steps must pass)
- Crash-recovery test (restarts the whole server): `python lab/crash_test.py --pgdata <data dir> --report` (Windows service: see lab/README.md)
- UI: `cd ui && npm install && npm run dev` (http://localhost:5173, needs the API running)
- API: `uvicorn backend.app.main:app --reload` (docs at http://localhost:8000/docs); tests: `python -m pytest backend/tests -q`

## Layout
- `db/schema`, `db/functions`, `db/triggers`, `db/seed`
- `backend/`, `ui/`, `lab/` (load tests, benchmarks, invariant checks, crash test), `docs/`
