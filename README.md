# Online Auction and Bidding Engine

**A Concurrency-Safe Bidding System with Live Anomaly Analysis.** Course project for Advance Database Lab (AIL-401), BS(CS) 7A, Bahria University Karachi Campus.

The database is the source of truth: every bidding rule (minimum increment, budget, deadline, anti-sniping, proxy bidding, closing) lives in PostgreSQL as PL/pgSQL procedures, triggers and constraints. The backend only calls procedures. A bidding-war lab fires many bidders at once to show what goes wrong without concurrency control, and how each fix removes it.

Team: Muhammad Zyan, Khubaib Hassan, Syed Muhammad Ali.

## Layout

| Folder | What is in it |
| --- | --- |
| `db/` | Schema, procedures (`auction_pkg`), triggers, demo seed, bulk data generator, smoke test, rebuild scripts. See `db/README.md`. |
| `backend/` | FastAPI app: connection pool, endpoints that call the procedures, live feed over Server-Sent Events. See `backend/README.md`. |
| `ui/` | React app: auctions, live auction page, seller dashboard, admin view, bidding-war lab. See `ui/README.md`. |
| `lab/` | Bidding-war simulator (6 failure scenarios; naive, pessimistic and optimistic strategies), benchmark, query lab (indexes, CLUSTER, joins), crash-recovery test, full regression. See `lab/README.md`. |
| `docs/` | Project brief, database concepts, ER diagram, results, screenshots. |

## Quick start

Needs PostgreSQL 14+, Python 3.11+ and Node.js 18+.

```
pip install -r requirements.txt
.\db\rebuild.ps1 -RunTests                 # Windows (or: RUN_TESTS=1 bash db/rebuild.sh)
python db/seed/generate_bulk.py            # 10k users, 50k items, ~500k bids
uvicorn backend.app.main:app --reload      # API on http://localhost:8000/docs
cd ui && npm install && npm run dev        # UI on http://localhost:5173
```

Full regression (scratch database `auction_test`): `python lab/regression.py`.

Results: [benchmark](docs/results/benchmark_report.md), [indexing](docs/results/indexing_report.md), [crash recovery](docs/results/crash_recovery.md).

![Bidding-war lab](docs/screenshots/lab_page.png)
