import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api.js";
import { useEventSource, useInterval } from "../hooks.js";
import LiveLine from "../components/LiveLine.jsx";

// Ready-made experiments: each row shows one failure, then its fix(es).
const BASE = { mode: "naive", scenario: "crowd", isolation: "read_committed", bidders: 40, auctions: 1, rounds: 5, delay: 0, retries: 3 };
const P = (x) => ({ ...BASE, ...x });
const GROUPS = [
  { name: "Lost update", items: [
    ["naive", P({ delay: 0.05 })],
    ["row locks", P({ mode: "safe" })],
    ["optimistic", P({ mode: "optimistic", delay: 0.02, retries: 6 })],
    ["Serializable + retry", P({ isolation: "serializable", delay: 0.05, retries: 6 })],
  ] },
  { name: "Deadlock", items: [
    ["naive", P({ scenario: "crossing", bidders: 20, rounds: 1, delay: 0.05 })],
    ["lock ordering", P({ mode: "safe", scenario: "crossing", bidders: 20, rounds: 1 })],
  ] },
  { name: "Write skew", items: [
    ["naive", P({ scenario: "write_skew", bidders: 20, rounds: 1, delay: 0.05 })],
    ["wallet lock", P({ mode: "safe", scenario: "write_skew", bidders: 20, rounds: 1 })],
  ] },
  { name: "Closing race", items: [
    ["naive", P({ scenario: "closing_race", bidders: 20, rounds: 1, delay: 0.1 })],
    ["row lock + real clock", P({ mode: "safe", scenario: "closing_race", bidders: 20, rounds: 1 })],
  ] },
  { name: "Double extension", items: [
    ["naive", P({ scenario: "double_extension", bidders: 20, rounds: 1, delay: 0.05 })],
    ["extend under the lock", P({ mode: "safe", scenario: "double_extension", bidders: 20, rounds: 1 })],
  ] },
  { name: "Proxy race", items: [
    ["naive", P({ scenario: "proxy_race", bidders: 20, rounds: 1, delay: 0.05 })],
    ["one-step resolution", P({ mode: "safe", scenario: "proxy_race", bidders: 20, rounds: 1 })],
  ] },
];

const FINDING_TEXT = {
  overspend_stopped_by_check_constraint: "overspends stopped only by the CHECK constraint",
  insufficient_funds: "bids rejected cleanly: insufficient funds",
  overdrawn_wallets: "wallets overdrawn",
  bids_after_close: "bids stored after the auction closed",
  max_extensions: "most extensions on one auction",
  max_deadline_moved_s: "deadline moved by (s)",
  max_seconds_after_last_bid: "deadline after the last bid (s)",
  extend_by_s: "extend_by (s)",
  stacked_auctions: "auctions with stacked extensions",
  wrong_leader: "auctions led by the lower maximum",
  wrong_price: "auctions at the wrong price",
};

const sum = (o) => Object.values(o || {}).reduce((a, b) => a + b, 0);

function Status({ ok, children }) {
  // never color alone: icon + words
  return (
    <span className={`badge ${ok ? "good" : "bad"}`}>
      <span aria-hidden="true">{ok ? "✓ " : "! "}</span>
      {children}
    </span>
  );
}

function Tile({ label, value, note, tone }) {
  return (
    <div className={`tile ${tone || ""}`}>
      <div className="tile-label">{label}</div>
      <div className="tile-value">{value}</div>
      {note && <div className="tile-note">{note}</div>}
    </div>
  );
}

export default function Simulator() {
  const [params, setParams] = useState(GROUPS[0].items[0][1]);
  const [runs, setRuns] = useState([]);
  const [current, setCurrent] = useState(null);
  const [error, setError] = useState(null);
  const [history, setHistory] = useState([]);       // panel snapshots
  const [totals, setTotals] = useState({ deadlocks: 0, errors: 0, rollbacks: 0 });
  const [latestPanel, setLatestPanel] = useState(null);

  const loadRuns = () => api.get("/lab/runs").then((r) => r.ok && setRuns(r.data));
  useEffect(() => {
    loadRuns();
  }, []);

  const live = useEventSource("/stream/panel?interval=1&invariants_every=0", {
    panel: (s) => {
      setLatestPanel(s);
      setHistory((h) => [...h, s].slice(-120));
      setTotals((t) => ({
        deadlocks: t.deadlocks + (s.deadlocks || 0),
        errors: t.errors + sum(s.logged_errors),
        rollbacks: t.rollbacks + (s.rollbacks || 0),
      }));
    },
  });

  const running = current?.status === "running";
  useInterval(
    async () => {
      const r = await api.get(`/lab/runs/${current.id}`);
      if (r.ok) {
        setCurrent(r.data);
        if (r.data.status !== "running") loadRuns();
      }
    },
    700,
    running
  );

  async function start() {
    setError(null);
    const r = await api.post("/lab/runs", { ...params, bidders: Number(params.bidders), auctions: Number(params.auctions), rounds: Number(params.rounds), delay: Number(params.delay) });
    if (r.status === 202) setCurrent(r.data);
    else setError(typeof r.data?.detail === "string" ? r.data.detail : JSON.stringify(r.data?.detail));
  }

  const set = (k) => (e) => setParams((p) => ({ ...p, [k]: e.target.value }));
  const res = current?.result;
  const attempts = history.map((s) => ({ t: s.at, v: s.attempts_per_s }));
  const waits = history.map((s) => ({ t: s.at, v: s.lock_waits }));

  return (
    <section>
      <div className="page-head">
        <h1>Bidding-war lab</h1>
        <span className={`live-dot ${live ? "on" : ""}`}>{live ? "panel live" : "connecting…"}</span>
      </div>
      <p className="muted">
        Fires many bidders at the same instant (they wait at a barrier first), then checks the invariants. Runs on the server with one database connection per bidder. Each run uses fresh auctions.
      </p>

      <div className="card">
        <div className="preset-groups">
          {GROUPS.map((g) => (
            <div className="presets" key={g.name}>
              <span className="preset-name">{g.name}</span>
              {g.items.map(([label, p]) => (
                <button key={label} className={JSON.stringify(p) === JSON.stringify(params) ? "active" : ""} onClick={() => setParams(p)} disabled={running}>
                  {label}
                </button>
              ))}
            </div>
          ))}
        </div>
        <div className="filters">
          <label>Mode<select value={params.mode} onChange={set("mode")}><option value="naive">naive (unsafe)</option><option value="safe">safe (row locks)</option><option value="optimistic">optimistic (version)</option></select></label>
          <label>Scenario<select value={params.scenario} onChange={set("scenario")}>
            <option value="crowd">crowd</option><option value="crossing">crossing pairs</option><option value="write_skew">write skew</option>
            <option value="closing_race">closing race</option><option value="double_extension">double extension</option><option value="proxy_race">proxy race</option>
          </select></label>
          <label>Isolation<select value={params.isolation} onChange={set("isolation")}><option value="read_committed">Read Committed</option><option value="repeatable_read">Repeatable Read</option><option value="serializable">Serializable</option></select></label>
          <label>Bidders<input className="narrow" type="number" min="2" max="60" value={params.bidders} onChange={set("bidders")} /></label>
          <label>Auctions<input className="narrow" type="number" min="1" value={params.auctions} onChange={set("auctions")} disabled={params.scenario !== "crowd"} /></label>
          <label>Rounds<input className="narrow" type="number" min="1" value={params.rounds} onChange={set("rounds")} disabled={params.scenario !== "crowd"} /></label>
          <label title="naive and optimistic: pause between read and write, widens the race window">Race delay (s)<input className="narrow" type="number" step="0.01" min="0" value={params.delay} onChange={set("delay")} disabled={params.mode === "safe"} /></label>
          <label>Retries<input className="narrow" type="number" min="0" max="10" value={params.retries} onChange={set("retries")} /></label>
          <button className="primary" onClick={start} disabled={running}>{running ? "Running…" : "Run"}</button>
        </div>
        {error && <div className="message bad"><span aria-hidden="true">!</span> {error}</div>}
        {current?.status === "failed" && <div className="message bad"><span aria-hidden="true">!</span> {current.error}</div>}
      </div>

      <h2>Live concurrency panel</h2>
      <div className="tiles">
        <Tile label="Deadlocks (since page opened)" value={totals.deadlocks} tone={totals.deadlocks ? "bad" : ""} note="detected by PostgreSQL" />
        <Tile label="Aborted and retried" value={totals.errors} tone={totals.errors ? "warn" : ""} note="deadlock or serialization failure" />
        <Tile label="Rollbacks" value={totals.rollbacks} />
        <Tile label="Database sessions" value={latestPanel?.sessions?.total ?? "–"} note={latestPanel ? `${latestPanel.sessions.active} active` : ""} />
      </div>
      <div className="two-col">
        <LiveLine title="Bid attempts per second" unit="bids/s" points={attempts} />
        <LiveLine title="Sessions waiting on a lock" unit="sessions" points={waits} />
      </div>
      {latestPanel?.waiting?.length > 0 && (
        <div className="card">
          <h3>Waiting right now</h3>
          <ul className="feed">
            {latestPanel.waiting.map((w) => <li key={w.pid}>pid {w.pid} · {w.wait_event} · {w.ms} ms · <code>{w.query}</code></li>)}
          </ul>
        </div>
      )}

      {res && (
        <div className="card">
          <h2>Result of this run</h2>
          <div className="tiles">
            <Tile label="Invariant violations" value={sum(res.violations)} tone={sum(res.violations) ? "bad" : "good"} note={sum(res.violations) ? "anomalies found" : "all invariants hold"} />
            <Tile label="Throughput" value={`${res.throughput_per_s}`} note="bid attempts / s" />
            <Tile label="Latency p95" value={`${res.latency_ms.p95} ms`} note={`p50 ${res.latency_ms.p50} ms`} />
            <Tile label="Lock wait" value={`${res.lock_wait_ms ?? 0} ms`} note={`up to ${res.max_waiting ?? 0} sessions waiting`} />
            <Tile label="Retries per 1000 bids" value={res.retries_per_1000} note={Object.entries(res.errors).map(([k, v]) => `${k} ${v}`).join(", ") || "none"} />
          </div>
          <div className="two-col">
            <div>
              <h3>Outcomes</h3>
              <table className="data compact">
                <tbody>{Object.entries(res.statuses).sort((a, b) => b[1] - a[1]).map(([k, v]) => <tr key={k}><td>{k}</td><td className="num">{v}</td></tr>)}</tbody>
              </table>
            </div>
            <div>
              <h3>Invariants</h3>
              {sum(res.violations) === 0 ? (
                <Status ok>0 violations</Status>
              ) : (
                <table className="data compact">
                  <tbody>{Object.entries(res.violations).map(([k, v]) => <tr key={k}><td><Status ok={false}>{k}</Status></td><td className="num">{v}</td></tr>)}</tbody>
                </table>
              )}
              {res.findings && Object.keys(res.findings).length > 0 && (
                <table className="data compact findings">
                  <tbody>{Object.entries(res.findings).filter(([, v]) => typeof v !== "object").map(([k, v]) => <tr key={k}><td>{FINDING_TEXT[k] || k}</td><td className="num">{v ?? "–"}</td></tr>)}</tbody>
                </table>
              )}
              {res.finals.filter((f) => f.lost_update).slice(0, 5).map((f) => (
                <p key={f.auction_id} className="small">
                  <Link to={`/auctions/${f.auction_id}`}>Auction {f.auction_id}</Link>: stored high bid {f.high_bid}, but the best bid was {f.best_bid} (lost update)
                </p>
              ))}
            </div>
          </div>
        </div>
      )}

      <h2>All runs</h2>
      <table className="data">
        <thead>
          <tr>
            <th>Mode</th><th>Scenario</th><th>Isolation</th><th className="num">Bidders</th><th className="num">Attempts</th>
            <th className="num">Bids/s</th><th className="num">p95 ms</th><th className="num">Deadlocks</th><th className="num">Serialization failures</th><th>Invariants</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => {
            const x = r.result;
            return (
              <tr key={r.id} className="clickable" onClick={() => setCurrent(r)}>
                <td>{r.params.mode}</td>
                <td>{r.params.scenario}</td>
                <td>{r.params.isolation.replace("_", " ")}</td>
                <td className="num">{r.params.bidders}</td>
                {x ? (
                  <>
                    <td className="num">{x.attempts}</td>
                    <td className="num">{x.throughput_per_s}</td>
                    <td className="num">{x.latency_ms.p95}</td>
                    <td className="num">{x.errors.DeadlockDetected || 0}</td>
                    <td className="num">{x.errors.SerializationFailure || 0}</td>
                    <td>{sum(x.violations) ? <Status ok={false}>{sum(x.violations)}</Status> : <Status ok>0</Status>}</td>
                  </>
                ) : (
                  <td colSpan="6" className="muted">{r.status}{r.error ? `: ${r.error}` : ""}</td>
                )}
              </tr>
            );
          })}
          {runs.length === 0 && <tr><td colSpan="10" className="muted">No runs yet. Pick a preset and press Run.</td></tr>}
        </tbody>
      </table>
      <p className="muted small">Runs are kept in the API's memory until it restarts. Naive runs leave anomalies in the data on purpose; rebuild the database to start clean.</p>
    </section>
  );
}
