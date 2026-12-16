"""Users and wallets."""

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse

from .. import db
from ..schemas import AmountIn, UserIn

router = APIRouter(prefix="/users", tags=["users"])

WALLET_HTTP = {"ok": 200, "user_not_found": 404, "invalid_amount": 422, "insufficient_funds": 409}


@router.get("")
def list_users(role: str | None = None, limit: int = 50, offset: int = 0):
    where, params = "", {"limit": min(limit, 500), "offset": offset}
    if role:
        where, params["role"] = "WHERE u.role = %(role)s::user_role", role
    return db.query(f"""
        SELECT u.id, u.name, u.email, u.role, w.balance, w.held_amount,
               w.balance - w.held_amount AS free
        FROM users u JOIN wallets w ON w.user_id = u.id
        {where} ORDER BY u.id LIMIT %(limit)s OFFSET %(offset)s""", params)


@router.post("", status_code=201)
def create_user(body: UserIn):
    row = db.call("create_user", "SELECT auction_pkg.create_user(%s, %s, %s::user_role, %s) AS id",
                  (body.name, body.email, body.role, body.balance))
    return get_user(row["id"])


@router.get("/{user_id}")
def get_user(user_id: int):
    row = db.query_one("""
        SELECT u.id, u.name, u.email, u.role, u.created_at,
               w.balance, w.held_amount, w.balance - w.held_amount AS free, w.version
        FROM users u JOIN wallets w ON w.user_id = u.id WHERE u.id = %s""", (user_id,))
    if row is None:
        raise HTTPException(404, "user not found")
    return row


@router.post("/{user_id}/deposit")
def deposit(user_id: int, body: AmountIn):
    status = db.call("deposit", "SELECT auction_pkg.deposit(%s, %s) AS status",
                     (user_id, body.amount), user_id=user_id, amount=body.amount)["status"]
    return JSONResponse({"status": status}, WALLET_HTTP.get(status, 409))


@router.post("/{user_id}/withdraw")
def withdraw(user_id: int, body: AmountIn):
    status = db.call("withdraw", "SELECT auction_pkg.withdraw(%s, %s) AS status",
                     (user_id, body.amount), user_id=user_id, amount=body.amount)["status"]
    return JSONResponse({"status": status}, WALLET_HTTP.get(status, 409))


@router.get("/{user_id}/bids")
def bid_history(user_id: int, limit: int = 50):
    # uses the bids(bidder_id, created_at) index
    return db.query("""
        SELECT b.id, b.auction_id, i.title, b.amount, b.is_auto, b.created_at,
               a.status, a.current_high_bidder = b.bidder_id AS leading, a.winner_id = b.bidder_id AS won
        FROM bids b JOIN auctions a ON a.id = b.auction_id JOIN items i ON i.id = a.item_id
        WHERE b.bidder_id = %s ORDER BY b.created_at DESC LIMIT %s""", (user_id, min(limit, 500)))


@router.get("/{user_id}/holds")
def holds(user_id: int):
    return db.query("""
        SELECT h.auction_id, i.title, h.amount, h.created_at, a.ends_at
        FROM holds h JOIN auctions a ON a.id = h.auction_id JOIN items i ON i.id = a.item_id
        WHERE h.user_id = %s ORDER BY a.ends_at""", (user_id,))
