import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, qs } from "../api.js";
import { money, timeLeft, useEventSource, useNow } from "../hooks.js";
import CategorySelect from "../components/CategorySelect.jsx";

const PAGE = 25;

export default function AuctionList() {
  const [filters, setFilters] = useState({ status: "open", category_id: "", sort: "ending_soon" });
  const [offset, setOffset] = useState(0);
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [flash, setFlash] = useState({});
  const now = useNow(1000);

  useEffect(() => {
    setLoading(true);
    api.get("/auctions" + qs({ ...filters, limit: PAGE, offset })).then((r) => {
      setRows(r.ok ? r.data : []);
      setLoading(false);
    });
  }, [filters, offset]);

  // Live: patch the rows we are showing when one of them changes.
  const live = useEventSource("/stream/auctions", {
    new_high_bid: (e) => patch(e),
    deadline_extended: (e) => patch(e),
    auction_closed: (e) => patch(e),
  });

  function patch(e) {
    setRows((rs) =>
      rs.map((r) =>
        r.id === e.auction_id
          ? {
              ...r,
              current_high_bid: e.high_bid,
              current_high_bidder: e.high_bidder,
              ends_at: e.ends_at,
              status: e.status,
              bid_count: e.type === "new_high_bid" ? Number(r.bid_count) + 1 : r.bid_count,
            }
          : r
      )
    );
    setFlash((f) => ({ ...f, [e.auction_id]: Date.now() }));
  }

  const set = (k) => (e) => {
    setOffset(0);
    setFilters((f) => ({ ...f, [k]: e.target.value }));
  };

  return (
    <section>
      <div className="page-head">
        <h1>Auctions</h1>
        <span className={`live-dot ${live ? "on" : ""}`}>{live ? "live" : "connecting…"}</span>
      </div>
      <div className="filters">
        <label>
          Status
          <select value={filters.status} onChange={set("status")}>
            <option value="open">open</option>
            <option value="closed">closed</option>
            <option value="">all</option>
          </select>
        </label>
        <label>
          Category
          <CategorySelect value={filters.category_id} onChange={set("category_id")} allowAll />
        </label>
        <label>
          Sort
          <select value={filters.sort} onChange={set("sort")}>
            <option value="ending_soon">ending soon</option>
            <option value="newest">newest</option>
          </select>
        </label>
      </div>

      <table className="data">
        <thead>
          <tr>
            <th>#</th>
            <th>Item</th>
            <th>Category</th>
            <th className="num">High bid</th>
            <th className="num">Bids</th>
            <th className="num">Time left</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((a) => {
            const left = new Date(a.ends_at).getTime() - now;
            const hot = flash[a.id] && now - flash[a.id] < 1500;
            return (
              <tr key={a.id} className={hot ? "flash" : ""}>
                <td>{a.id}</td>
                <td>
                  <Link to={`/auctions/${a.id}`}>{a.title}</Link>
                  <div className="muted small">{a.item_type}</div>
                </td>
                <td>{a.category}</td>
                <td className="num">{a.current_high_bid ? money(a.current_high_bid) : <span className="muted">start {money(a.start_price)}</span>}</td>
                <td className="num">{a.bid_count}</td>
                <td className={`num ${a.status === "open" && left < 60000 ? "urgent" : ""}`}>
                  {a.status === "open" ? timeLeft(left) : a.status}
                </td>
              </tr>
            );
          })}
          {!loading && rows.length === 0 && (
            <tr>
              <td colSpan="6" className="muted">No auctions match.</td>
            </tr>
          )}
        </tbody>
      </table>
      <div className="pager">
        <button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>Previous</button>
        <span className="muted">
          {offset + 1}–{offset + rows.length}
        </span>
        <button disabled={rows.length < PAGE} onClick={() => setOffset(offset + PAGE)}>Next</button>
      </div>
    </section>
  );
}
