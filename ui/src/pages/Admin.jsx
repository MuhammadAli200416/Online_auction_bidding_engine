import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, qs } from "../api.js";
import { money, when } from "../hooks.js";

// What each invariant from check_invariants() means, in words.
const INVARIANT_TEXT = {
  high_bid_is_max_bid: "the stored high bid is the biggest bid on the auction",
  winner_has_highest_bid: "a closed auction is won by its highest bidder",
  no_bid_after_close: "no bid was stored after the auction closed",
  bids_strictly_increasing: "each accepted bid is higher than the one before",
  held_equals_sum_of_holds: "a wallet's held money equals the sum of its holds",
  hold_matches_leader: "a hold exists only for the current leader, for the high bid",
  leader_has_hold: "the current leader has money on hold",
  deadline_not_stacked: "anti-sniping extensions never stack up",
};

const GOOD_OUTCOMES = new Set(["accepted", "outbid_by_proxy", "closed", "closed_no_bids", "ok", "created", "done"]);

function Audit() {
  const [f, setF] = useState({ auction_id: "", user_id: "", action: "", outcome: "", include_row_changes: false });
  const [rows, setRows] = useState([]);
  const [open, setOpen] = useState(null);
  const load = () => api.get("/admin/audit" + qs({ ...f, include_row_changes: f.include_row_changes || "", limit: 200 })).then((r) => r.ok && setRows(r.data));
  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const set = (k) => (e) => setF((x) => ({ ...x, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value }));
  return (
    <div className="card">
      <h2>Audit log</h2>
      <form className="filters" onSubmit={(e) => { e.preventDefault(); load(); }}>
        <label>Auction<input className="narrow" value={f.auction_id} onChange={set("auction_id")} /></label>
        <label>User<input className="narrow" value={f.user_id} onChange={set("user_id")} /></label>
        <label>
          Action
          <select value={f.action} onChange={set("action")}>
            <option value="">any</option>
            {["place_bid", "place_bid_naive", "set_max_bid", "close_auction", "create_auction", "deposit", "withdraw", "api_error", "lab_error"].map((a) => <option key={a}>{a}</option>)}
          </select>
        </label>
        <label>Outcome<input value={f.outcome} onChange={set("outcome")} placeholder="e.g. too_low" /></label>
        <label className="inline"><input type="checkbox" checked={f.include_row_changes} onChange={set("include_row_changes")} /> trigger rows</label>
        <button type="submit">Search</button>
      </form>
      <table className="data compact">
        <thead>
          <tr>
            <th>#</th><th>Time</th><th>Action</th><th>Auction</th><th>User</th><th className="num">Amount</th><th>Outcome</th><th>Reason</th><th>Isolation</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} onClick={() => setOpen(open === r.id ? null : r.id)} className="clickable">
              <td>{r.id}</td>
              <td className="nowrap">{when(r.at)}</td>
              <td>{r.action}</td>
              <td>{r.auction_id && <Link to={`/auctions/${r.auction_id}`}>{r.auction_id}</Link>}</td>
              <td>{r.user_id}</td>
              <td className="num">{money(r.amount)}</td>
              <td>
                <span className={`badge ${r.outcome === "row_change" ? "" : GOOD_OUTCOMES.has(r.outcome) ? "good" : "bad"}`}>{r.outcome}</span>
              </td>
              <td className="small">{r.reason}{open === r.id && r.details && <pre>{JSON.stringify(r.details, null, 2)}</pre>}</td>
              <td className="small">{r.isolation_level}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Invariants() {
  const [res, setRes] = useState(null);
  const [busy, setBusy] = useState(false);
  const [checkedAt, setCheckedAt] = useState(null);
  const run = async () => {
    setBusy(true);
    const r = await api.get("/admin/invariants?limit=200");
    setBusy(false);
    if (r.ok) {
      setRes(r.data);
      setCheckedAt(new Date());
    }
  };
  useEffect(() => {
    run();
  }, []);
  return (
    <div className="card">
      <div className="page-head">
        <h2>Invariant check</h2>
        <button onClick={run} disabled={busy}>{busy ? "Checking…" : "Run check"}</button>
      </div>
      <p className="muted small">The database re-reads all its data and checks the rules that must always hold (<code>auction_pkg.check_invariants()</code>). Unsafe lab runs break them on purpose; after a rebuild, or with only safe runs, the result is 0.</p>
      <ul className="invariant-help">
        {Object.entries(INVARIANT_TEXT).map(([k, v]) => <li key={k}><code>{k}</code>: {v}</li>)}
      </ul>
      {checkedAt && <p className="muted small">Checked at {checkedAt.toLocaleTimeString()}.</p>}
      {res && (res.ok ? (
        <div className="verdict good"><div className="verdict-title"><span aria-hidden="true">✓ </span>All invariants hold</div>The data is consistent: no anomalies anywhere in the database.</div>
      ) : (
        <>
          <div className="verdict bad"><div className="verdict-title"><span aria-hidden="true">! </span>{res.violations.length}{res.violations.length >= 200 ? "+" : ""} violations found</div>{Object.entries(res.summary).map(([k, v]) => `${k}: ${v}`).join(" · ")}. These come from unsafe runs (naive mode) that break the rules on purpose.</div>
          <table className="data compact">
            <thead><tr><th>Invariant</th><th>Auction</th><th>User</th><th>Detail</th></tr></thead>
            <tbody>
              {res.violations.map((v, i) => (
                <tr key={i}>
                  <td>{v.invariant}</td>
                  <td>{v.auction_id && <Link to={`/auctions/${v.auction_id}`}>{v.auction_id}</Link>}</td>
                  <td>{v.user_id}</td>
                  <td className="small">{v.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      ))}
    </div>
  );
}

function Holds() {
  const [rows, setRows] = useState([]);
  const [closed, setClosed] = useState(null);
  const load = () => api.get("/admin/wallets?limit=20").then((r) => r.ok && setRows(r.data));
  useEffect(() => {
    load();
  }, []);
  return (
    <div className="card">
      <div className="page-head">
        <h2>Money on hold</h2>
        <button
          onClick={async () => {
            const r = await api.post("/admin/close-expired");
            setClosed(r.ok ? r.data.closed : "error");
            load();
          }}
        >
          Close expired auctions
        </button>
      </div>
      {closed !== null && <p className="small">Closed {closed} expired auction(s), each in its own transaction.</p>}
      <table className="data compact">
        <thead><tr><th>User</th><th className="num">Balance</th><th className="num">Held</th><th className="num">Free</th><th className="num">Holds</th></tr></thead>
        <tbody>
          {rows.map((w) => (
            <tr key={w.user_id}>
              <td>#{w.user_id} {w.name}</td>
              <td className="num">{money(w.balance)}</td>
              <td className="num">{money(w.held_amount)}</td>
              <td className="num">{money(w.free)}</td>
              <td className="num">{w.holds}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function Admin() {
  const [tab, setTab] = useState("audit");
  return (
    <section>
      <h1>Admin</h1>
      <div className="tabs" role="tablist">
        {[["audit", "Audit log"], ["invariants", "Invariants"], ["holds", "Wallets and closing"]].map(([k, label]) => (
          <button key={k} role="tab" aria-selected={tab === k} className={tab === k ? "active" : ""} onClick={() => setTab(k)}>{label}</button>
        ))}
      </div>
      {tab === "audit" && <Audit />}
      {tab === "invariants" && <Invariants />}
      {tab === "holds" && <Holds />}
    </section>
  );
}
