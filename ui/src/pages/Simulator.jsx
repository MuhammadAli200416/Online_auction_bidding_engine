import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api.js";
import { useEventSource, useInterval } from "../hooks.js";
import LiveLine from "../components/LiveLine.jsx";

// Ready-made experiments. Each card shows one failure: first the unsafe
// version (it should break), then the fix(es) (they should not).
const BASE = { mode: "naive", scenario: "crowd", isolation: "read_committed", bidders: 40, auctions: 1, rounds: 5, delay: 0, retries: 3 };
const P = (x) => ({ ...BASE, ...x });
const GROUPS = [
  {
    name: "Lost update", scenario: "crowd",
    what: "40 bidders bid on one auction at the same instant. Two of them read the same high bid, and the lower bid overwrites the higher one.",
    fix: "Lock the auction row (SELECT ... FOR UPDATE), check a version number, or use Serializable and retry.",
    items: [
      ["Unsafe", P({ delay: 0.05 })],
      ["Fix: row locks", P({ mode: "safe" })],
      ["Fix: optimistic", P({ mode: "optimistic", delay: 0.02, retries: 6 })],
      ["Fix: Serializable", P({ isolation: "serializable", delay: 0.05, retries: 6 })],
    ],
  },
  {
    name: "Deadlock", scenario: "crossing",
    what: "Pairs of bidders outbid each other, so each transaction locks the two wallets in opposite order and waits for the other.",
    fix: "Always lock wallets in the same order (lowest user id first).",
    items: [
      ["Unsafe", P({ scenario: "crossing", bidders: 20, rounds: 1, delay: 0.05 })],
      ["Fix: lock ordering", P({ mode: "safe", scenario: "crossing", bidders: 20, rounds: 1 })],
    ],
  },
  {
    name: "Write skew", scenario: "write_skew",
    what: "One bidder bids on two auctions at once. Each bid checks the balance alone and both pass, so together they spend more than the wallet holds.",
    fix: "Lock the bidder's wallet row before checking the free balance.",
    items: [
      ["Unsafe", P({ scenario: "write_skew", bidders: 20, rounds: 1, delay: 0.05 })],
      ["Fix: wallet lock", P({ mode: "safe", scenario: "write_skew", bidders: 20, rounds: 1 })],
    ],
  },
  {
    name: "Closing race", scenario: "closing_race",
    what: "Bids arrive exactly at the deadline while the auction is being closed. Bids slip in after the close.",
    fix: "Lock the auction row, then check status and the deadline with the real clock (clock_timestamp()).",
    items: [
      ["Unsafe", P({ scenario: "closing_race", bidders: 20, rounds: 1, delay: 0.1 })],
      ["Fix: row lock + real clock", P({ mode: "safe", scenario: "closing_race", bidders: 20, rounds: 1 })],
    ],
  },
  {
    name: "Double extension", scenario: "double_extension",
    what: "Several last-second bids each extend the deadline by 30 s, so the extensions stack up (minutes instead of 30 s).",
    fix: "Extend under the row lock with greatest(ends_at, bid time + 30 s), so extensions never add up.",
    items: [
      ["Unsafe", P({ scenario: "double_extension", bidders: 20, rounds: 1, delay: 0.05 })],
      ["Fix: extend under the lock", P({ mode: "safe", scenario: "double_extension", bidders: 20, rounds: 1 })],
    ],
  },
  {
    name: "Proxy race", scenario: "proxy_race",
    what: "Two bidders set automatic maximums at the same time. The lower maximum ends up leading, or the price is wrong.",
    fix: "Resolve all automatic bids in one step under the auction row lock.",
    items: [
      ["Unsafe", P({ scenario: "proxy_race", bidders: 20, rounds: 1, delay: 0.05 })],
      ["Fix: one-step resolution", P({ mode: "safe", scenario: "proxy_race", bidders: 20, rounds: 1 })],
    ],
  },
];

// The main thing each scenario measures, so a run can say "broken" or "correct" in words.
const CHECKS = {
  crowd: { what: "auction(s) store a high bid lower than the best bid (lost update)", count: (r) => r.finals.filter((f) => f.lost_update).length },
  crossing: { what: "deadlock(s) detected by PostgreSQL", count: (r) => r.errors.DeadlockDetected || 0 },
  write_skew: { what: "overspend(s) that only the CHECK constraint stopped", count: (r) => (r.findings?.overspend_stopped_by_check_constraint || 0) + (r.findings?.overdrawn_wallets || 0) },
  closing_race: { what: "bid(s) stored after the auction closed", count: (r) => r.findings?.bids_after_close || 0 },
  double_extension: { what: "auction(s) whose deadline extensions stacked up", count: (r) => r.findings?.stacked_auctions || 0 },
  proxy_race: { what: "auction(s) with the wrong leader or wrong price", count: (r) => (r.findings?.wrong_leader || 0) + (r.findings?.wrong_price || 0) },
};

const same = (a, b) => Object.keys(BASE).every((k) => String(a[k]) === String(b[k]));
// Which preset (if any) these settings came from.
function presetOf(params) {
  for (const g of GROUPS) for (const [label, p] of g.items) if (same(p, params)) return { group: g, label, unsafe: label === "Unsafe" };
  return null;
}

// Plain-words verdict for one finished run.
function verdict(run) {
  const r = run.result;
  const check = CHECKS[run.params.scenario];
  const found = check.count(r);
  const violations = sum(r.violations);
  const problems = found + violations;
  const preset = presetOf(run.params);
  const detail = `${found} ${check.what}; ${violations} invariant violation${violations === 1 ? "" : "s"}.`;
  if (preset?.unsafe) {
    return problems
      ? { tone: "warn", short: "bug shown", title: "Failure reproduced, as expected", detail: `The unsafe version broke: ${detail} Now run a fix for the same failure.` }
      : { tone: "", short: "race missed", title: "The race did not happen this time", detail: `${detail} Timing races are random; press the button again.` };
  }
  if (preset) {
    return problems
      ? { tone: "bad", short: "unexpected", title: "Unexpected: the fix still shows problems", detail }
      : { tone: "good", short: "correct", title: "Correct: the fix works", detail: `${detail} Same load as the unsafe run, nothing went wrong.` };
  }
  return problems
    ? { tone: "bad", short: "problems", title: "Problems found", detail }
    : { tone: "good", short: "correct", title: "No problems found", detail };
}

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

function Verdict({ run }) {
  const v = verdict(run);
  return (
    <div className={`verdict ${v.tone}`} role="status">
      <div className="verdict-title">
        <span aria-hidden="true">{v.tone === "good" ? "✓ " : v.tone === "" ? "~ " : "! "}</span>
        {v.title}
      </div>
      <div>{v.detail}</div>
    </div>
  );
}

const describeRun = (params) => {
  const p = presetOf(params);
  return p ? `${p.group.name}: ${p.label.toLowerCase()}` : `${params.scenario.replace(/_/g, " ")}, ${params.mode}`;
};

export default function Simulator() {
  const [params, setParams] = useState(GROUPS[0].items[0][1]);
  const [runs, setRuns] = useState([]);
  const [current, setCurrent] = useState(null);
  const [error, setError] = useState(null);
  const [history, setHistory] = useState([]);       // panel snapshots
  const [totals, setTotals] = useState({ deadlocks: 0, errors: 0, rollbacks: 0 });
  const [latestPanel, setLatestPanel] = useState(null);
  const resultRef = useRef(null);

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
        if (r.data.status !== "running") {
          loadRuns();
          setTimeout(() => resultRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
        }
      }
    },
    700,
    running
  );

  async function start(p = params) {
    setError(null);
    setParams(p);
    const r = await api.post("/lab/runs", { ...p, bidders: Number(p.bidders), auctions: Number(p.auctions), rounds: Number(p.rounds), delay: Number(p.delay), retries: Number(p.retries) });
    if (r.status === 202) setCurrent(r.data);
    else setError(typeof r.data?.detail === "string" ? r.data.detail : JSON.stringify(r.data?.detail));
  }

  const set = (k) => (e) => setParams((p) => ({ ...p, [k]: e.target.value }));
  const res = current?.result;
  const attempts = history.map((s) => ({ t: s.at, v: s.attempts_per_s }));
  const waits = history.map((s) => ({ t: s.at, v: s.lock_waits }));
  const currentPreset = current && presetOf(current.params);

  return (
    <section>
      <div className="page-head">
        <h1>Bidding-war lab</h1>
        <span className={`live-dot ${live ? "on" : ""}`}>{live ? "panel live" : "connecting…"}</span>
      </div>
      <ol className="steps">
        <li><strong>Pick a failure</strong> below and press <em>Unsafe</em>: many bidders fire at the same instant and the naive code breaks.</li>
        <li>Press a <strong>Fix</strong> button on the same card: same load, safe code.</li>
        <li>Read the <strong>verdict</strong>. After every run the database re-checks its rules with <code>check_invariants()</code>, so the answer comes from the data, not from the app.</li>
      </ol>

      <div className="scenario-grid">
        {GROUPS.map((g) => (
          <div className={`card scenario ${currentPreset?.group === g ? "selected" : ""}`} key={g.name}>
            <h3>{g.name}</h3>
            <p className="small"><span className="label">What goes wrong:</span> {g.what}</p>
            <p className="small"><span className="label">The fix:</span> {g.fix}</p>
            <p className="small muted">Expect: <em>Unsafe</em> shows the problem, every <em>Fix</em> shows 0.</p>
            <div className="row">
              {g.items.map(([label, p]) => (
                <button key={label} className={label === "Unsafe" ? "unsafe" : "fixbtn"} onClick={() => start(p)} disabled={running} title="Runs right away">
                  <span aria-hidden="true">▶ </span>{label}
                </button>
              ))}
            </div>
          </div>
        ))}
      </div>

      {error && <div className="message bad"><span aria-hidden="true">!</span> {error}</div>}

      <div ref={resultRef} style={{ scrollMarginTop: 70 }} />
      {running && (
        <div className="card running">
          <span className="spinner" aria-hidden="true" /> Running <strong>{describeRun(current.params)}</strong> with {current.params.bidders} bidders firing at once… watch the live panel below.
        </div>
      )}
      {current?.status === "failed" && <div className="message bad"><span aria-hidden="true">!</span> {current.error}</div>}

      {res && !running && (
        <div className="card">
          <div className="page-head">
            <h2>Result: {describeRun(current.params)}</h2>
            <span className="muted small">{current.params.mode} · {current.params.isolation.replace("_", " ")} · {current.params.bidders} bidders</span>
          </div>
          <Verdict run={current} />
          <div className="tiles">
            <Tile label="Invariant violations" value={sum(res.violations)} tone={sum(res.violations) ? "bad" : "good"} note={sum(res.violations) ? "anomalies found" : "all invariants hold"} />
            <Tile label="Throughput" value={`${res.throughput_per_s}`} note="bid attempts / s" />
            <Tile label="Latency p95" value={`${res.latency_ms.p95} ms`} note={`p50 ${res.latency_ms.p50} ms`} />
            <Tile label="Lock wait" value={`${res.lock_wait_ms ?? 0} ms`} note={`up to ${res.max_waiting ?? 0} sessions waiting`} />
            <Tile label="Retries per 1000 bids" value={res.retries_per_1000} note={Object.entries(res.errors).map(([k, v]) => `${k} ${v}`).join(", ") || "none"} />
          </div>
          {res.retries_per_1000 > 0 && current.params.mode !== "naive" && (
            <p className="small muted">Retries are expected for this strategy: the database detected a conflict, rolled the bid back and it was tried again. Nothing was half written.</p>
          )}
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

      <details className="card custom-run">
        <summary>Custom run (advanced): choose mode, isolation level and load yourself</summary>
        <div className="filters">
          <label>Mode<select value={params.mode} onChange={set("mode")}><option value="naive">naive (unsafe)</option><option value="safe">safe (row locks)</option><option value="optimistic">optimistic (version)</option></select></label>
          <label>Scenario<select value={params.scenario} onChange={set("scenario")}>
            {GROUPS.map((g) => <option key={g.scenario} value={g.scenario}>{g.name}</option>)}
          </select></label>
          <label>Isolation<select value={params.isolation} onChange={set("isolation")}><option value="read_committed">Read Committed</option><option value="repeatable_read">Repeatable Read</option><option value="serializable">Serializable</option></select></label>
          <label>Bidders<input className="narrow" type="number" min="2" max="60" value={params.bidders} onChange={set("bidders")} /></label>
          <label>Auctions<input className="narrow" type="number" min="1" value={params.auctions} onChange={set("auctions")} disabled={params.scenario !== "crowd"} /></label>
          <label>Rounds<input className="narrow" type="number" min="1" value={params.rounds} onChange={set("rounds")} disabled={params.scenario !== "crowd"} /></label>
          <label title="naive and optimistic: pause between read and write, widens the race window">Race delay (s)<input className="narrow" type="number" step="0.01" min="0" value={params.delay} onChange={set("delay")} disabled={params.mode === "safe"} /></label>
          <label>Retries<input className="narrow" type="number" min="0" max="10" value={params.retries} onChange={set("retries")} /></label>
          <button className="primary" onClick={() => start()} disabled={running}>{running ? "Running…" : "Run"}</button>
        </div>
        <p className="muted small">Bidders up to 60. Scenarios other than lost update need an even number of bidders. Race delay is ignored by the safe mode.</p>
      </details>

      <h2>All runs</h2>
      <table className="data">
        <thead>
          <tr>
            <th>Run</th><th>Isolation</th><th className="num">Bidders</th><th className="num">Attempts</th>
            <th className="num">Bids/s</th><th className="num">p95 ms</th><th className="num">Deadlocks</th><th className="num">Serialization failures</th><th>Invariants</th><th>Verdict</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => {
            const x = r.result;
            const v = x && verdict(r);
            return (
              <tr key={r.id} className={`clickable ${current?.id === r.id ? "selected" : ""}`} onClick={() => setCurrent(r)} title="Show this run's result">
                <td>{describeRun(r.params)}<div className="muted small">{r.params.mode}</div></td>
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
                    <td><span className={`badge ${v.tone === "good" ? "good" : v.tone === "bad" ? "bad" : v.tone === "warn" ? "warn" : ""}`}>{v.short}</span></td>
                  </>
                ) : (
                  <td colSpan="7" className="muted">{r.status}{r.error ? `: ${r.error}` : ""}</td>
                )}
              </tr>
            );
          })}
          {runs.length === 0 && <tr><td colSpan="10" className="muted">No runs yet. Press a button on one of the cards above.</td></tr>}
        </tbody>
      </table>
      <p className="muted small">Click a row to see its result again. Runs are kept in the API's memory until it restarts. Each run uses fresh auctions; unsafe runs leave anomalies in the data on purpose (the Admin invariant check will show them), so rebuild the database to start clean.</p>
    </section>
  );
}
