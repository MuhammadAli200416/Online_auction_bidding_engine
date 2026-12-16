"""FastAPI app. Run from the project folder:

    uvicorn backend.app.main:app --reload

Interactive docs: http://localhost:8000/docs
"""

from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import config, db
from .events import hub
from .routes import admin, auctions, lab, stream, users


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.open_pool()
    hub.start()
    yield
    hub.stop()
    db.close_pool()


app = FastAPI(title="Online Auction and Bidding Engine API", version="0.1.0", lifespan=lifespan,
              description="Thin layer over the auction_pkg procedures. All bidding rules live in PostgreSQL.")
app.add_middleware(CORSMiddleware, allow_origins=config.CORS_ORIGINS, allow_methods=["*"],
                   allow_headers=["*"])

for r in (users.router, auctions.router, admin.router, stream.router, lab.router):
    app.include_router(r)


@app.get("/health", tags=["admin"])
def health():
    row = db.query_one("SELECT current_setting('server_version') AS server_version, "
                       "current_setting('transaction_isolation') AS default_isolation")
    return {"ok": True, **row, "listener_connected": hub.connected, "pool": db.pool.get_stats()}


# ---- errors raised by the database ---------------------------------------------

@app.exception_handler(db.RetriesExhausted)
async def retries_exhausted(_: Request, exc: db.RetriesExhausted):
    return JSONResponse({"status": "retry_later", "detail": str(exc), "sqlstate": exc.sqlstate}, 503)


@app.exception_handler(psycopg.errors.IntegrityError)
async def integrity_error(_: Request, exc: psycopg.errors.IntegrityError):
    # constraint or RAISE ... USING ERRCODE from a procedure such as create_auction
    status = 409 if isinstance(exc, psycopg.errors.UniqueViolation) else 422
    return JSONResponse({"status": "rejected", "detail": exc.diag.message_primary,
                         "sqlstate": exc.sqlstate}, status)


@app.exception_handler(psycopg.errors.DataError)
async def data_error(_: Request, exc: psycopg.errors.DataError):
    # bad values, e.g. a number too large for numeric(12,2) or text where a number is expected
    return JSONResponse({"status": "invalid_input", "detail": exc.diag.message_primary,
                         "sqlstate": exc.sqlstate}, 422)
