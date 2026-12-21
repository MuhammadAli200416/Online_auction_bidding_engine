import { Fragment, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, describe } from "../api.js";
import QuickUsers from "../components/QuickUsers.jsx";
import { clock, money, timeLeft, useActingUser, useEventSource, useNow, when } from "../hooks.js";

const OK = new Set(["accepted", "closed", "closed_no_bids"]);

export default function AuctionPage() {
  const { id } = useParams();
  const { userId, user, refreshWallet } = useActingUser();
  const [auction, setAuction] = useState(null);
  const [skew, setSkew] = useState(0);              // server clock minus browser clock, in ms
  const [bids, setBids] = useState([]);
  const [feed, setFeed] = useState([]);
  const [amount, setAmount] = useState("");
  const [maxAmount, setMaxAmount] = useState("");
  const [message, setMessage] = useState(null);
  const [extendedAt, setExtendedAt] = useState(0);
  const [busy, setBusy] = useState(false);
  const now = useNow(200);

  async function load() {
    const [a, b] = await Promise.all([api.get(`/auctions/${id}`), api.get(`/auctions/${id}/bids?limit=15`)]);
    if (a.ok) {
      setAuction(a.data);
      // countdown uses the server's clock: correct for a browser clock that is off
      setSkew(Date.now() + a.data.seconds_left * 1000 - new Date(a.data.ends_at).getTime());
      setAmount((v) => v || String(a.data.next_min_bid));
    } else setAuction({ missing: true });
    if (b.ok) setBids(b.data);
  }

  useEffect(() => {
    setAuction(null);
    setFeed([]);
    setAmount("");
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  // Live updates for this auction only. Events arrive after COMMIT, never for rolled-back bids.
  const onEvent = (e) => {
    setFeed((f) => [e, ...f].slice(0, 30));
    if (e.type === "deadline_extended" || (auction && e.ends_at !== auction.ends_at && e.type !== "auction_closed")) {
      setExtendedAt(Date.now());
    }
    load();
    refreshWallet();
  };
  const live = useEventSource(`/stream/auctions?auction_id=${id}`, {
    new_high_bid: onEvent,
    deadline_extended: onEvent,
    auction_closed: onEvent,
  });

  async function submit(kind) {
    if (!userId) return setMessage({ ok: false, text: "Choose who you are acting as (top right) first." });
    setBusy(true);
    const r =
      kind === "bid"
        ? await api.post(`/auctions/${id}/bids`, { bidder_id: userId, amount })
        : await api.post(`/auctions/${id}/max-bid`, { bidder_id: userId, max_amount: maxAmount });
    setBusy(false);
    setMessage({ ok: OK.has(r.data?.status), status: r.data?.status, text: describe(r), extended: r.data?.extended });
    if (r.data?.extended) setExtendedAt(Date.now());
    load();
    refreshWallet();
  }

  async function closeNow(force) {
    const r = await api.post(`/auctions/${id}/close`, { force });
    setMessage({ ok: OK.has(r.data?.status), status: r.data?.status, text: describe(r) });
    load();
    refreshWallet();
  }

  if (!auction) return <p className="muted">Loading…</p>;
  if (auction.missing) return <p>Auction not found. <Link to="/">Back to the list</Link></p>;

  const left = new Date(auction.ends_at).getTime() - now + skew;
  const open = auction.status === "open" && left > 0;
  const isSeller = userId === auction.seller_id;
  const leading = userId && userId === auction.current_high_bidder;
  const recentlyExtended = now - extendedAt < 4000;
  const inWindow = open && left <= auction.snipe_window_seconds * 1000;

  return (
    <section className="auction">
      <p className="crumbs">
        <Link to="/">Auctions</Link> / {auction.category} / #{auction.id}
      </p>
      <div className="page-head">
        <h1>{auction.title}</h1>
        <span className={`live-dot ${live ? "on" : ""}`}>{live ? "live" : "connecting…"}</span>
      </div>

      <div className="auction-grid">
        <div className="card hero">
          <div className="muted small">{auction.current_high_bid ? "Current high bid" : "Starting price"}</div>
          <div className="hero-number">{money(auction.current_high_bid ?? auction.start_price)}</div>
          <div className="small">
            {auction.current_high_bid ? (
              <>
                by {auction.leader_name} (#{auction.current_high_bidder}){leading && <strong> · that's you</strong>}
              </>
            ) : (
              "No bids yet"
            )}
          </div>
          <div className={`countdown ${inWindow ? "urgent" : ""}`}>
            {auction.status === "open" ? (open ? timeLeft(left) : "ending…") : `auction ${auction.status}`}
          </div>
          {recentlyExtended && <div className="notice">Anti-sniping: deadline moved to 30 s after the last bid</div>}
          <div className="muted small">
            Ends {when(auction.ends_at)} · extended {auction.extension_count}×
            <br />A bid in the last {auction.snipe_window_seconds} s moves the end to {auction.extend_by_seconds} s after it.
          </div>
          {auction.status === "closed" && (
            <div className="result-line">
              {auction.winner_id ? (
                <>
                  Won by #{auction.winner_id} for <strong>{money(auction.final_price)}</strong>
                </>
              ) : (
                "Closed with no bids"
              )}
            </div>
          )}
        </div>

        <div className="card">
          <h2>Bid</h2>
          {isSeller ? (
            <>
              <p className="muted">You are the seller of this item.</p>
              {auction.status === "open" && (
                <div className="row">
                  <button onClick={() => closeNow(false)}>Close (only after the deadline)</button>
                  <button className="danger" onClick={() => closeNow(true)}>Close now</button>
                </div>
              )}
            </>
          ) : (
            <>
              <form
                onSubmit={(e) => {
                  e.preventDefault();
                  if (open && !busy) submit("bid");
                }}
              >
                <label className="stack">
                  Your bid (minimum {money(auction.next_min_bid)})
                  <div className="row">
                    <input type="number" step="0.01" value={amount} onChange={(e) => setAmount(e.target.value)} disabled={!open} />
                    <button type="submit" className="primary" disabled={!open || busy}>
                      Place bid
                    </button>
                  </div>
                </label>
                {open && (
                  <div className="quick-bids" aria-label="quick amounts">
                    {[0, 1, 3, 5].map((n) => {
                      const v = (Number(auction.next_min_bid) + n * Number(auction.min_increment)).toFixed(2);
                      return (
                        <button key={n} type="button" onClick={() => setAmount(v)} title={n === 0 ? "the lowest bid that is accepted" : `${n} increment${n > 1 ? "s" : ""} above the minimum`}>
                          {n === 0 ? "Minimum" : `+${n} step${n > 1 ? "s" : ""}`} · {money(v)}
                        </button>
                      );
                    })}
                  </div>
                )}
              </form>
              <label className="stack">
                Automatic bidding: your secret maximum
                <div className="row">
                  <input type="number" step="0.01" value={maxAmount} onChange={(e) => setMaxAmount(e.target.value)} disabled={!open} placeholder="e.g. 30000" />
                  <button disabled={!open || busy || !maxAmount} onClick={() => submit("max")}>
                    Set maximum
                  </button>
                </div>
                <span className="muted small">The engine bids for you, one increment at a time, up to this amount.</span>
              </label>
            </>
          )}
          {message && (
            <div className={`message ${message.ok ? "good" : "bad"}`} role="status">
              <span aria-hidden="true">{message.ok ? "✓" : "!"}</span> {message.text}
              {message.status && <code>{message.status}</code>}
            </div>
          )}
          {!userId && <QuickUsers role="bidder" label="Bid as:" />}
          {user && !isSeller && <p className="muted small">Your free money: {money(user.free)}</p>}
        </div>

        <div className="card">
          <h2>Top bids</h2>
          <table className="data compact">
            <thead>
              <tr>
                <th>Bidder</th>
                <th className="num">Amount</th>
                <th>Time</th>
              </tr>
            </thead>
            <tbody>
              {bids.map((b) => (
                <tr key={b.id} className={b.bidder_id === userId ? "mine" : ""}>
                  <td>
                    {b.bidder_name} #{b.bidder_id} {b.is_auto && <span className="tag">auto</span>}
                  </td>
                  <td className="num">{money(b.amount)}</td>
                  <td>{clock(b.created_at)}</td>
                </tr>
              ))}
              {bids.length === 0 && (
                <tr>
                  <td colSpan="3" className="muted">No bids yet.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>

        <div className="card">
          <h2>Live feed</h2>
          {feed.length === 0 && <p className="muted small">Waiting for changes… (open this page in a second window and bid there)</p>}
          <ul className="feed">
            {feed.map((e, i) => (
              <li key={i}>
                <span className="muted">{clock(e.at)}</span> <strong>{e.type.replace(/_/g, " ")}</strong>{" "}
                {e.high_bid != null && <>· {money(e.high_bid)} by #{e.high_bidder}</>}
              </li>
            ))}
          </ul>
        </div>

        <div className="card">
          <h2>Item</h2>
          <dl className="facts">
            <dt>Type</dt>
            <dd>{auction.item_type}</dd>
            <dt>Seller</dt>
            <dd>
              {auction.seller_name} #{auction.seller_id}
            </dd>
            {auction.condition && (
              <>
                <dt>Condition</dt>
                <dd>{auction.condition}</dd>
              </>
            )}
            {auction.weight_kg != null && (
              <>
                <dt>Weight</dt>
                <dd>{auction.weight_kg} kg</dd>
              </>
            )}
            {auction.dimensions && (
              <>
                <dt>Size</dt>
                <dd>{auction.dimensions}</dd>
              </>
            )}
            {Object.entries(auction.subtype || {}).map(([k, v]) =>
              v === null ? null : (
                <Fragment key={k}>
                  <dt>{k.replace(/_/g, " ")}</dt>
                  <dd>{String(v)}</dd>
                </Fragment>
              )
            )}
            <dt>Increment</dt>
            <dd>{money(auction.min_increment)}</dd>
          </dl>
          {auction.description && <p>{auction.description}</p>}
        </div>
      </div>
    </section>
  );
}
