"""Live events: PostgreSQL LISTEN/NOTIFY in, Server-Sent Events out.

One background thread keeps a dedicated connection on
`LISTEN auction_events` (the channel the auctions_notify trigger uses).
Every committed change to an auction arrives here as a small JSON message
and is copied to each open SSE stream's queue.

CONCEPT: SERVER-SENT EVENTS. The browser opens one long HTTP request
(`new EventSource(url)`) and the server keeps writing lines like
    event: new_high_bid
    data: {"auction_id": 7, ...}
followed by a blank line. One direction only (server to browser), plain
HTTP, and the browser reconnects by itself if the connection drops.
"""

import asyncio
import json
import logging
import threading
import time

import psycopg

from . import config

log = logging.getLogger("events")
CHANNEL = "auction_events"


class EventHub:
    def __init__(self):
        self._subscribers: set[tuple[asyncio.Queue, asyncio.AbstractEventLoop]] = set()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.connected = False

    # ---- subscribers (called from async SSE endpoints) --------------------
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        with self._lock:
            self._subscribers.add((q, asyncio.get_running_loop()))
        return q

    def unsubscribe(self, q: asyncio.Queue):
        with self._lock:
            self._subscribers = {s for s in self._subscribers if s[0] is not q}

    def publish(self, event: dict):
        with self._lock:
            targets = list(self._subscribers)
        for q, loop in targets:
            loop.call_soon_threadsafe(self._offer, q, event)

    @staticmethod
    def _offer(q: asyncio.Queue, event: dict):
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            pass                                  # a stuck browser must not slow everyone else

    # ---- listener thread ------------------------------------------------------
    def start(self):
        self._thread = threading.Thread(target=self._run, name="pg-listener", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _run(self):
        while not self._stop.is_set():
            try:
                with psycopg.connect(config.DATABASE_URL, autocommit=True) as conn:
                    conn.execute(f"LISTEN {CHANNEL}")
                    self.connected = True
                    while not self._stop.is_set():
                        for note in conn.notifies(timeout=1.0):
                            try:
                                self.publish(json.loads(note.payload))
                            except json.JSONDecodeError:
                                log.warning("bad payload on %s: %r", CHANNEL, note.payload)
            except psycopg.Error as exc:
                self.connected = False
                log.warning("listener lost its connection (%s); retrying in 2 s", exc)
                time.sleep(2)
        self.connected = False


hub = EventHub()


def sse(event: str, data) -> str:
    """Format one Server-Sent Event."""
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"
