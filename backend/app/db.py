"""Database access: one connection pool, plain queries, and procedure calls with retry.

CONCEPT: CONNECTION POOL. Opening a PostgreSQL connection costs a few
milliseconds and a server process, and the server allows only 100 at a
time. The pool keeps a few connections open and lends one to each
request; the request gives it back when done.

The API is synchronous on purpose: FastAPI runs plain `def` endpoints in a
thread pool, and synchronous psycopg works on Windows without any
event-loop settings (async psycopg needs a selector loop there).

No bidding rule lives here. `call()` only runs a procedure, retries it when
PostgreSQL aborts the transaction (deadlock or serialization failure), and
logs each such failure in a SEPARATE transaction, because the failed one
has been rolled back and took any audit row with it.
"""

import json
import random
import threading
import time
from collections import deque
from contextlib import contextmanager

import psycopg
from psycopg import errors
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from . import config

ISOLATION = {
    "read_committed": psycopg.IsolationLevel.READ_COMMITTED,
    "repeatable_read": psycopg.IsolationLevel.REPEATABLE_READ,
    "serializable": psycopg.IsolationLevel.SERIALIZABLE,
}
RETRYABLE = (errors.DeadlockDetected, errors.SerializationFailure)

pool: ConnectionPool | None = None


class RetriesExhausted(Exception):
    """A procedure kept failing with deadlocks / serialization failures."""

    def __init__(self, sqlstate: str, attempts: int):
        super().__init__(f"gave up after {attempts} attempts ({sqlstate})")
        self.sqlstate, self.attempts = sqlstate, attempts


class Metrics:
    """Latencies and retries of procedure calls made through this API (for the live panel)."""

    def __init__(self):
        self._lock = threading.Lock()
        self._calls = deque(maxlen=5000)          # (finished_at, seconds, retries)

    def record(self, seconds: float, retries: int):
        with self._lock:
            self._calls.append((time.time(), seconds, retries))

    def since(self, t: float):
        with self._lock:
            return [c for c in self._calls if c[0] >= t]


metrics = Metrics()


def open_pool():
    global pool
    pool = ConnectionPool(config.DATABASE_URL, min_size=config.POOL_MIN, max_size=config.POOL_MAX,
                          kwargs={"row_factory": dict_row}, open=True, name="api")
    pool.wait(timeout=15)


def close_pool():
    if pool is not None:
        pool.close()


@contextmanager
def connection():
    with pool.connection() as conn:
        yield conn


def query(sql: str, params=None) -> list[dict]:
    with pool.connection() as conn:
        return conn.execute(sql, params).fetchall()


def query_one(sql: str, params=None) -> dict | None:
    with pool.connection() as conn:
        return conn.execute(sql, params).fetchone()


def log_failure(action: str, exc: psycopg.Error, attempt: int, auction_id=None, user_id=None, amount=None):
    """Write the failure in its own short transaction (the failed one is gone)."""
    try:
        with pool.connection() as conn:
            conn.execute("SELECT auction_pkg._log('api_error', %s, %s, %s, %s, %s, %s::jsonb)",
                         (auction_id, user_id, amount, exc.sqlstate, str(exc).splitlines()[0],
                          json.dumps({"procedure": action, "attempt": attempt})))
    except psycopg.Error:
        pass                                   # logging must never hide the real error


def call(action: str, sql: str, params, *, isolation: str | None = None,
         auction_id=None, user_id=None, amount=None) -> dict:
    """Run one procedure call in its own transaction, retrying aborted transactions."""
    start, retries = time.perf_counter(), 0
    for attempt in range(config.MAX_RETRIES + 1):
        with pool.connection() as conn:
            if isolation:
                conn.isolation_level = ISOLATION[isolation]
            try:
                row = conn.execute(sql, params).fetchone()
                conn.commit()
                metrics.record(time.perf_counter() - start, retries)
                return row
            except RETRYABLE as exc:
                conn.rollback()
                log_failure(action, exc, attempt, auction_id, user_id, amount)
                if attempt == config.MAX_RETRIES:
                    metrics.record(time.perf_counter() - start, retries)
                    raise RetriesExhausted(exc.sqlstate, attempt + 1) from exc
                retries += 1
            finally:
                if isolation:
                    conn.rollback()                 # isolation can only change outside a transaction
                    conn.isolation_level = None     # back to the server default before returning to the pool
        time.sleep(random.uniform(0.005, 0.03) * (attempt + 1))   # back off, then retry


def call_procedure_autocommit(sql: str, params=None) -> dict | None:
    """CALL a procedure that COMMITs internally: it must not run inside a transaction block."""
    with pool.connection() as conn:
        conn.autocommit = True
        try:
            cur = conn.execute(sql, params)
            return cur.fetchone() if cur.description else None
        finally:
            conn.autocommit = False
