# 5-minute demo script

Goal: show that the auction engine stays correct when many people bid at once, and that the rules live in the database. One presenter drives, the others can take a section each (suggested split in brackets).

## Before the demo (10 minutes earlier)

```
.\db\rebuild.ps1 -RunTests                 # clean database, smoke test passes
python db/seed/generate_bulk.py --scale 0.2 # bidders with money for the lab
uvicorn backend.app.main:app               # terminal 1
cd ui; npm run dev                         # terminal 2, open http://localhost:5173
```

- Open three browser tabs: the auction list, the Bidding-war lab, and `docs/results/benchmark_report.md` (on GitHub or in VS Code preview).
- Create one auction ending in about 3 minutes on the Seller page (any item), so a live countdown is running.
- Pick two bidders in the "Acting as" box and note their ids.
- Do not run the crash test during the demo: it restarts the database server. Show its report instead.

## 0:00 – 0:30 The problem (Ali)

> "In the last seconds of an auction everyone bids at once. A naive system records the wrong winner, accepts bids after the close, lets people spend money twice, or deadlocks. Our engine puts every rule inside PostgreSQL so that cannot happen."

Show the architecture diagram (`docs/diagrams/architecture.png`) for five seconds: browser, FastAPI, PostgreSQL with the `auction_pkg` procedures.

## 0:30 – 1:30 A normal auction, live (Ali)

1. Open the auction you created. Point at the countdown and the current price.
2. As bidder A, bid the minimum. As bidder B (second tab), bid below it: the page says **too low**. That rejection came from `place_bid` in the database, and it is in the audit log.
3. B bids higher: A's tab updates by itself (Server-Sent Events from `pg_notify`).
4. With under 10 seconds left, bid again: the deadline jumps to 30 seconds after the bid (anti-sniping), shown live.

## 1:30 – 3:30 The bidding-war lab (Khubaib)

On the Bidding-war lab page, each failure has a card. Press its red **Unsafe** button, then a green **Fix** button: each starts a run right away and takes a few seconds. The coloured verdict at the top of the result says whether the run broke (as expected for Unsafe) or is correct (as expected for a Fix); it comes from the database's own invariant check.

| Click | Say | Point at |
| --- | --- | --- |
| Lost update → **Unsafe** | "40 bidders fire at the same instant. No locks." | Invariant violations > 0, stored high bid below the best bid |
| Lost update → **Fix: row locks** | "Same load, one `SELECT ... FOR UPDATE`." | 0 violations; the live panel shows sessions waiting on the lock |
| Closing race → **Unsafe** | "Bids arrive just before the deadline while the auction closes." | "bids stored after the auction closed" |
| Closing race → **Fix: row lock + real clock** | "The deadline is checked with `clock_timestamp()` after the lock." | 0 |
| Deadlock → **Unsafe**, then **Fix: lock ordering** | "Two bidders lock each other's wallets in opposite order; we always lock the lowest user id first." | Deadlocks tile, then 0 |

If time allows: Double extension (naive moves the deadline 5 minutes, the fix 30 seconds) or Proxy race.

## 3:30 – 4:30 What it costs (Ali)

Open `benchmark_report.md`, show the throughput chart and read three lines:

- "Only the unsafe code breaks the rules."
- "Row locks at Read Committed are correct and the fastest: about 530 bids per second."
- "The same unsafe code becomes correct at Serializable, because PostgreSQL aborts conflicting transactions; that costs over 600 retries per 1,000 bids. Optimistic locking also retries a lot when everyone bids on the same item."

## 4:30 – 5:00 Indexing and crash recovery (Zyan)

- From `indexing_report.md`: "The top-bids query on half a million bids went from 13.6 ms to 0.011 ms with the composite index, and `CLUSTER` cut the pages read by two thirds."
- From `crash_recovery.md`: "We killed the server in the middle of closing auctions. After the restart, every committed close was there, the half-finished one had vanished completely, and no money was lost."

Close with: "Every rule is in the database, every failure is reproducible, and every fix is measured."

## If something goes wrong

| Problem | Fix |
| --- | --- |
| Lab says "only N clean bidders" | Run `python db/seed/generate_bulk.py --scale 0.2` again, or rebuild |
| Naive run shows 0 violations | Run it again; races depend on timing. The presets add a delay to make them reliable |
| Live page not updating | Check the API terminal; refresh the page (SSE reconnects) |
| "a run is already in progress" | Wait for the current run to finish |
