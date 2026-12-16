"""Admin views: audit log, invariant check, closing expired auctions, and the
data behind the live concurrency panel."""

import time

from fastapi import APIRouter

from .. import db

router = APIRouter(prefix="/admin", tags=["admin"])

BID_ACTIONS = ("place_bid", "place_bid_naive", "set_max_bid")
ERROR_ACTIONS = ("api_error", "lab_error")


@router.get("/audit")
def audit(auction_id: int | None = None, user_id: int | None = None, action: str | None = None,
          outcome: str | None = None, include_row_changes: bool = False, limit: int = 100):
    """Newest first. Trigger rows ('bids.insert', ...) are hidden unless include_row_changes."""
    where, params = [], {"limit": min(limit, 1000)}
    for col, val in (("auction_id", auction_id), ("user_id", user_id), ("action", action), ("outcome", outcome)):
        if val is not None:
            where.append(f"{col} = %({col})s")
            params[col] = val
    if not include_row_changes:
        where.append("outcome IS DISTINCT FROM 'row_change'")
    return db.query(f"""
        SELECT id, at, action, auction_id, user_id, amount, outcome, reason, isolation_level, details
        FROM audit_log {"WHERE " + " AND ".join(where) if where else ""}
        ORDER BY id DESC LIMIT %(limit)s""", params)


@router.get("/invariants")
def invariants(limit: int = 200):
    """Anomaly detector. Empty `violations` = the data is consistent."""
    rows = db.query("SELECT * FROM auction_pkg.check_invariants() LIMIT %s", (min(limit, 5000),))
    summary: dict[str, int] = {}
    for r in rows:
        summary[r["invariant"]] = summary.get(r["invariant"], 0) + 1
    return {"ok": not rows, "summary": summary, "violations": rows}


@router.post("/close-expired")
def close_expired():
    """CALL the procedure that closes each expired auction in its own transaction."""
    row = db.call_procedure_autocommit("CALL auction_pkg.close_expired_auctions(NULL)")
    return {"closed": row["p_closed"] if row else 0}


@router.get("/wallets")
def wallets_with_holds(limit: int = 50):
    """Users with money on hold, biggest first."""
    return db.query("""
        SELECT w.user_id, u.name, w.balance, w.held_amount, w.balance - w.held_amount AS free,
               (SELECT count(*) FROM holds h WHERE h.user_id = w.user_id) AS holds
        FROM wallets w JOIN users u ON u.id = w.user_id
        WHERE w.held_amount > 0 ORDER BY w.held_amount DESC LIMIT %s""", (min(limit, 500),))


class PanelState:
    """Remembers the previous tick so the panel can show per-second rates."""

    def __init__(self):
        self.last_audit_id = None
        self.last_db = None
        self.last_time = time.time()
        self.ticks = 0


def panel_snapshot(state: PanelState, invariants_every: int) -> dict:
    """One tick of the live concurrency panel (runs in a worker thread)."""
    now = time.time()
    elapsed = max(now - state.last_time, 1e-6)
    with db.connection() as conn:
        max_id = conn.execute("SELECT COALESCE(max(id), 0) AS m FROM audit_log").fetchone()["m"]
        outcomes, errors = {}, {}
        if state.last_audit_id is not None:
            # only rows written since the last tick: a primary-key range scan, cheap
            for r in conn.execute("""
                    SELECT action, outcome, count(*) AS n FROM audit_log
                    WHERE id > %s AND id <= %s AND (action = ANY(%s) OR action = ANY(%s))
                    GROUP BY 1, 2""", (state.last_audit_id, max_id, list(BID_ACTIONS), list(ERROR_ACTIONS))):
                bucket = errors if r["action"] in ERROR_ACTIONS else outcomes
                bucket[r["outcome"]] = bucket.get(r["outcome"], 0) + r["n"]
        dbstat = conn.execute("""
            SELECT deadlocks, xact_commit, xact_rollback, conflicts
            FROM pg_stat_database WHERE datname = current_database()""").fetchone()
        waits = conn.execute("""
            SELECT pid, wait_event, round(extract(epoch FROM clock_timestamp() - query_start)::numeric * 1000) AS ms,
                   left(regexp_replace(query, '\\s+', ' ', 'g'), 90) AS query
            FROM pg_stat_activity
            WHERE datname = current_database() AND wait_event_type = 'Lock'
            ORDER BY query_start LIMIT 10""").fetchall()
        sessions = conn.execute("""
            SELECT count(*) AS total, count(*) FILTER (WHERE state = 'active') AS active
            FROM pg_stat_activity WHERE datname = current_database()""").fetchone()
        violations = None
        if invariants_every and state.ticks % invariants_every == 0:
            violations = {r["invariant"]: r["n"] for r in conn.execute(
                "SELECT invariant, count(*) AS n FROM auction_pkg.check_invariants() GROUP BY 1")}

    delta = {}
    if state.last_db is not None:
        delta = {k: dbstat[k] - state.last_db[k] for k in dbstat}
    api_calls = db.metrics.since(state.last_time)
    latencies = sorted(c[1] for c in api_calls)

    snap = {
        "at": now,
        "interval_s": round(elapsed, 2),
        "attempts_per_s": round(sum(outcomes.values()) / elapsed, 1),
        "accepted_per_s": round((outcomes.get("accepted", 0) + outcomes.get("outbid_by_proxy", 0)) / elapsed, 1),
        "outcomes": outcomes,
        "logged_errors": errors,                       # deadlocks / serialization failures logged by API or lab
        "deadlocks": delta.get("deadlocks", 0),        # detected by PostgreSQL since last tick
        "commits": delta.get("xact_commit", 0),
        "rollbacks": delta.get("xact_rollback", 0),
        "lock_waits": len(waits),
        "waiting": waits,
        "sessions": sessions,
        "pool": db.pool.get_stats() if db.pool else {},
        "api": {"calls": len(latencies),
                "p50_ms": round(latencies[len(latencies) // 2] * 1000, 1) if latencies else None,
                "p95_ms": round(latencies[int(0.95 * (len(latencies) - 1))] * 1000, 1) if latencies else None,
                "retries": sum(c[2] for c in api_calls)},
        "violations": violations,                      # None on ticks where the check did not run
    }
    state.last_audit_id, state.last_db, state.last_time = max_id, dbstat, now
    state.ticks += 1
    return snap


@router.get("/activity")
def activity():
    """One panel snapshot without rates (handy for debugging; the UI uses /stream/panel)."""
    return panel_snapshot(PanelState(), invariants_every=1)
