"""Bidding-war simulator, started from the UI.

A browser can only keep about 6 requests open to one server, so it cannot
fire 50 bidders at the same instant. The simulator therefore runs here, on
the server: the same code as `python lab/bidding_war.py`, in a background
thread, with one database connection per bidder. The UI starts a run, watches
the live panel stream while it runs, and then reads the result.

Only one run at a time, so runs never disturb each other's numbers.
Bidders are capped at 60: the API pool (20) and the bidders share
PostgreSQL's 100 connections.
"""

import threading
import time
import uuid
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from lab.bidding_war import LabError, run_war

from .. import config

router = APIRouter(prefix="/lab", tags=["lab"])

_runs: dict[str, dict] = {}
_lock = threading.Lock()


class RunIn(BaseModel):
    mode: Literal["naive", "safe", "optimistic"] = "safe"
    scenario: Literal["crowd", "crossing", "write_skew", "closing_race", "double_extension", "proxy_race"] = "crowd"
    isolation: Literal["read_committed", "repeatable_read", "serializable"] = "read_committed"
    bidders: int = Field(20, ge=2, le=60)
    auctions: int = Field(1, ge=1, le=50)
    rounds: int = Field(5, ge=1, le=50)
    delay: float = Field(0.0, ge=0, le=1, description="naive and optimistic: seconds between read and write")
    retries: int = Field(3, ge=0, le=10)
    seed: int | None = None


def _worker(run_id: str, params: dict):
    try:
        result = run_war(dsn=config.DATABASE_URL, **params)
        update = {"status": "done", "result": result}
    except LabError as exc:
        update = {"status": "failed", "error": str(exc)}
    except Exception as exc:                       # report anything else instead of dying silently
        update = {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}
    with _lock:
        _runs[run_id].update(update, finished_at=time.time())


@router.post("/runs", status_code=202)
def start_run(body: RunIn):
    with _lock:
        if any(r["status"] == "running" for r in _runs.values()):
            raise HTTPException(409, "a run is already in progress")
        run_id = uuid.uuid4().hex[:8]
        _runs[run_id] = {"id": run_id, "status": "running", "params": body.model_dump(),
                         "started_at": time.time(), "finished_at": None, "result": None, "error": None}
    threading.Thread(target=_worker, args=(run_id, body.model_dump()), daemon=True,
                     name=f"lab-{run_id}").start()
    return _runs[run_id]


@router.get("/runs")
def list_runs():
    with _lock:
        return sorted(_runs.values(), key=lambda r: r["started_at"], reverse=True)


@router.get("/runs/{run_id}")
def get_run(run_id: str):
    with _lock:
        run = _runs.get(run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    return run
