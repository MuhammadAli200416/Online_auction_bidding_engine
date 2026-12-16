"""Server-Sent Event streams.

Browser side:
    const es = new EventSource("http://localhost:8000/stream/auctions?auction_id=7");
    es.addEventListener("new_high_bid", e => console.log(JSON.parse(e.data)));

    const panel = new EventSource("http://localhost:8000/stream/panel");
    panel.addEventListener("panel", e => render(JSON.parse(e.data)));
"""

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from ..events import hub, sse
from .admin import PanelState, panel_snapshot

router = APIRouter(prefix="/stream", tags=["live"])

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
KEEPALIVE_S = 15


@router.get("/auctions")
async def auction_events(request: Request, auction_id: int | None = None):
    """Committed auction changes: new_high_bid, deadline_extended, auction_closed, auction_created.
    Without auction_id you get every auction (for lists and the admin view)."""

    async def gen():
        q = hub.subscribe()
        try:
            yield "retry: 3000\n\n"                        # browser reconnect delay
            while not await request.is_disconnected():
                try:
                    event = await asyncio.wait_for(q.get(), timeout=KEEPALIVE_S)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"               # comment line, keeps proxies from closing it
                    continue
                if auction_id is None or event.get("auction_id") == auction_id:
                    yield sse(event.get("type", "message"), event)
        finally:
            hub.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)


@router.get("/panel")
async def panel(request: Request, interval: float = 1.0, invariants_every: int = 10):
    """Live concurrency panel: one 'panel' event every `interval` seconds.
    The invariant check reads every bid (about 1 s on 500k bids), so it only
    runs every `invariants_every` ticks (0 = never)."""
    interval = min(max(interval, 0.25), 10.0)

    async def gen():
        state = PanelState()
        yield "retry: 3000\n\n"
        await run_in_threadpool(panel_snapshot, state, 0)  # baseline for the first rates
        while not await request.is_disconnected():
            await asyncio.sleep(interval)
            snap = await run_in_threadpool(panel_snapshot, state, invariants_every)
            yield sse("panel", snap)

    return StreamingResponse(gen(), media_type="text/event-stream", headers=SSE_HEADERS)
