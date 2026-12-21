# UI (React)

The web front end: live auction page, seller dashboard, admin audit view, and the bidding-war lab with its live concurrency panel. It only calls the FastAPI backend; all rules stay in the database.

## Run (development)

Needs Node.js 18 or newer. In two terminals, from the project folder:

```
uvicorn backend.app.main:app --reload       # terminal 1: the API on port 8000
cd ui
npm install                                 # first time only
npm run dev                                 # terminal 2: the UI on http://localhost:5173
```

The dev server forwards `/api/*` to `http://localhost:8000` (`vite.config.js`), so there is nothing to configure. Set `API_URL` if the API runs elsewhere.

## Pages

| Page | What to try |
| --- | --- |
| Auctions (`/`) | Open auctions, ending soonest first; filter by category (includes subcategories). Rows update live. |
| Auction (`/auctions/:id`) | Pick a user at the top right, bid, or set a maximum for automatic bidding. Open the same auction in a second window as another user: each bid shows up in the other window right after it commits. Bid in the last 10 s to see the anti-sniping extension. |
| Seller (`/seller`) | Act as a seller (#2 or #3 in the demo data), create an auction with its subtype fields, and see results. |
| Admin (`/admin`) | Audit log with filters (click a row for details), the invariant check, money on hold, and "close expired auctions". |
| Bidding-war lab (`/lab`) | One card per failure with a plain-words explanation; its Unsafe and Fix buttons start a run at once, and the result opens with a verdict (failure reproduced / fix correct) based on the database's invariant check. A Custom run section keeps all the settings. The live panel shows bid attempts per second, lock waits, deadlocks and retries; the table at the bottom compares runs. |

There is no login: "Acting as" in the header picks which user you are, and it is saved in the browser.

## Files

- `src/api.js`: fetch wrapper and the text for each status code
- `src/hooks.js`: `useEventSource` (Server-Sent Events), countdown and formatting helpers
- `src/pages/`: one file per page
- `src/components/LiveLine.jsx`: the small live line chart (SVG, hover crosshair, "Show values" table)
