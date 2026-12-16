"""Categories, auctions, bids, proxy bids and closing.

Every write goes through one auction_pkg procedure; this file only turns
its status code into an HTTP status:
    201  accepted / outbid_by_proxy (the bid was recorded)
    404  auction or bidder not found
    409  a bidding rule said no (too_low, auction_closed, insufficient_funds, ...)
    422  invalid_amount
    503  still deadlocking / serialization failures after the retries

For the concurrency lab, send the header
    X-Isolation-Level: read_committed | repeatable_read | serializable
to run that one call at another isolation level.
"""

import json
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Header, HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from .. import db
from ..schemas import AuctionIn, BidIn, CloseIn, MaxBidIn

router = APIRouter(tags=["auctions"])

BID_HTTP = {"accepted": 201, "outbid_by_proxy": 201, "auction_not_found": 404,
            "bidder_not_found": 404, "invalid_amount": 422}
CLOSE_HTTP = {"closed": 200, "closed_no_bids": 200, "auction_not_found": 404}
RESULT_FIELDS = "(r).status, (r).auction_id, (r).high_bid, (r).high_bidder, (r).ends_at, (r).extended"


def isolation_level(value: str | None) -> str | None:
    if value and value not in db.ISOLATION:
        raise HTTPException(422, f"X-Isolation-Level must be one of {sorted(db.ISOLATION)}")
    return value


# ---- categories --------------------------------------------------------------

@router.get("/categories")
def categories():
    """The whole tree, walked with a recursive CTE, each row with its path."""
    return db.query("""
        WITH RECURSIVE tree AS (
            SELECT id, name, parent_id, 1 AS depth, name::text AS path
            FROM categories WHERE parent_id IS NULL
            UNION ALL
            SELECT c.id, c.name, c.parent_id, t.depth + 1, t.path || ' > ' || c.name
            FROM categories c JOIN tree t ON c.parent_id = t.id)
        SELECT * FROM tree ORDER BY path""")


# ---- auctions ------------------------------------------------------------------

@router.get("/auctions")
def list_auctions(status: str | None = "open", category_id: int | None = None, seller_id: int | None = None,
                  sort: str = "ending_soon", limit: int = 50, offset: int = 0):
    """sort = ending_soon (uses the partial index on open auctions) or newest."""
    where, params = [], {"limit": min(limit, 500), "offset": offset}
    if status:
        where.append("a.status = %(status)s::auction_status")
        params["status"] = status
    if seller_id:
        where.append("i.seller_id = %(seller)s")
        params["seller"] = seller_id
    if category_id:
        # the category and everything below it
        where.append("""i.category_id IN (
            WITH RECURSIVE sub AS (SELECT id FROM categories WHERE id = %(cat)s
                                   UNION ALL SELECT c.id FROM categories c JOIN sub ON c.parent_id = sub.id)
            SELECT id FROM sub)""")
        params["cat"] = category_id
    order = "a.ends_at ASC" if sort == "ending_soon" else "a.id DESC"
    return db.query(f"""
        SELECT a.id, a.status, i.title, i.item_type, c.name AS category, i.seller_id,
               a.start_price, a.min_increment, a.current_high_bid, a.current_high_bidder,
               a.ends_at, a.extension_count, a.winner_id, a.final_price,
               (SELECT count(*) FROM bids b WHERE b.auction_id = a.id) AS bid_count
        FROM auctions a JOIN items i ON i.id = a.item_id JOIN categories c ON c.id = i.category_id
        {"WHERE " + " AND ".join(where) if where else ""}
        ORDER BY {order} LIMIT %(limit)s OFFSET %(offset)s""", params)


@router.post("/auctions", status_code=201)
def create_auction(body: AuctionIn):
    ends_at = body.ends_at
    if ends_at is None:
        if body.duration_minutes is None:
            raise HTTPException(422, "give ends_at or duration_minutes")
        ends_at = datetime.now(timezone.utc) + timedelta(minutes=body.duration_minutes)
    d = body.details
    row = db.call("create_auction", """
        SELECT auction_pkg.create_auction(
            p_seller => %(seller)s, p_category => %(cat)s, p_item_type => %(type)s::item_type,
            p_title => %(title)s, p_start_price => %(start)s, p_min_increment => %(inc)s,
            p_ends_at => %(ends)s,
            p_details => CASE WHEN %(has_details)s
                              THEN ROW(%(cond)s::text, %(weight)s::numeric, %(dims)s::text)::item_details END,
            p_subtype => %(subtype)s::jsonb, p_description => %(descr)s,
            p_snipe_window => make_interval(secs => %(window)s), p_extend_by => make_interval(secs => %(extend)s)
        ) AS id""", {
        "seller": body.seller_id, "cat": body.category_id, "type": body.item_type, "title": body.title,
        "start": body.start_price, "inc": body.min_increment, "ends": ends_at,
        "has_details": d is not None, "cond": d and d.condition, "weight": d and d.weight_kg,
        "dims": d and d.dimensions, "subtype": json.dumps(body.subtype, default=str),
        "descr": body.description, "window": body.snipe_window_seconds, "extend": body.extend_by_seconds})
    return get_auction(row["id"])


@router.get("/auctions/{auction_id}")
def get_auction(auction_id: int):
    row = db.query_one("""
        SELECT a.*, i.title, i.description, i.item_type, i.category_id, c.name AS category,
               i.seller_id, s.name AS seller_name, l.name AS leader_name,
               (i.details).condition, (i.details).weight_kg, (i.details).dimensions,
               COALESCE(to_jsonb(e), to_jsonb(v), to_jsonb(k)) - 'item_id' - 'item_type' AS subtype,
               extract(epoch FROM a.snipe_window)::int AS snipe_window_seconds,
               extract(epoch FROM a.extend_by)::int AS extend_by_seconds,
               greatest(extract(epoch FROM a.ends_at - clock_timestamp()), 0) AS seconds_left,
               COALESCE(a.current_high_bid + a.min_increment, a.start_price) AS next_min_bid,
               (SELECT count(*) FROM bids b WHERE b.auction_id = a.id) AS bid_count
        FROM auctions a
        JOIN items i ON i.id = a.item_id
        JOIN categories c ON c.id = i.category_id
        JOIN users s ON s.id = i.seller_id
        LEFT JOIN users l ON l.id = a.current_high_bidder
        LEFT JOIN electronics_items e ON e.item_id = i.id
        LEFT JOIN vehicle_items v ON v.item_id = i.id
        LEFT JOIN collectible_items k ON k.item_id = i.id
        WHERE a.id = %s""", (auction_id,))
    if row is None:
        raise HTTPException(404, "auction not found")
    row.pop("snipe_window"), row.pop("extend_by")     # intervals: sent as seconds above
    return row


@router.get("/auctions/{auction_id}/bids")
def auction_bids(auction_id: int, limit: int = 20):
    # top bids first: read straight from the bids(auction_id, amount DESC) index
    return db.query("""
        SELECT b.id, b.bidder_id, u.name AS bidder_name, b.amount, b.is_auto, b.created_at
        FROM bids b JOIN users u ON u.id = b.bidder_id
        WHERE b.auction_id = %s ORDER BY b.amount DESC LIMIT %s""", (auction_id, min(limit, 500)))


@router.get("/auctions/{auction_id}/history")
def auction_history(auction_id: int):
    """The object-relational view: the whole bid history nested inside the auction
    row as an array of the composite type bid_entry (db/schema/04_nested_history.sql)."""
    row = db.query_one("""
        SELECT id, title, status, high_bid, bid_count,
               (SELECT COALESCE(json_agg(h), '[]') FROM unnest(history) AS h) AS history
        FROM auction_bid_history WHERE id = %s""", (auction_id,))
    if row is None:
        raise HTTPException(404, "auction not found")
    return row


@router.post("/auctions/{auction_id}/bids")
def place_bid(auction_id: int, body: BidIn, x_isolation_level: str | None = Header(None)):
    row = db.call("place_bid", f"SELECT {RESULT_FIELDS} FROM auction_pkg.place_bid(%s, %s, %s) r",
                  (auction_id, body.bidder_id, body.amount), isolation=isolation_level(x_isolation_level),
                  auction_id=auction_id, user_id=body.bidder_id, amount=body.amount)
    return JSONResponse(_json(row), BID_HTTP.get(row["status"], 409))


@router.post("/auctions/{auction_id}/max-bid")
def set_max_bid(auction_id: int, body: MaxBidIn, x_isolation_level: str | None = Header(None)):
    row = db.call("set_max_bid", f"SELECT {RESULT_FIELDS} FROM auction_pkg.set_max_bid(%s, %s, %s) r",
                  (auction_id, body.bidder_id, body.max_amount), isolation=isolation_level(x_isolation_level),
                  auction_id=auction_id, user_id=body.bidder_id, amount=body.max_amount)
    return JSONResponse(_json(row), BID_HTTP.get(row["status"], 409))


@router.post("/auctions/{auction_id}/close")
def close_auction(auction_id: int, body: CloseIn | None = None):
    force = bool(body and body.force)
    row = db.call("close_auction", f"SELECT {RESULT_FIELDS} FROM auction_pkg.close_auction(%s, %s) r",
                  (auction_id, force), auction_id=auction_id)
    return JSONResponse(_json(row), CLOSE_HTTP.get(row["status"], 409))


def _json(row: dict) -> dict:
    """Decimals and datetimes to JSON-friendly values."""
    return jsonable_encoder(row)
