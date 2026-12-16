"""API tests against a real PostgreSQL database.

Run from the project folder, after a rebuild (the demo seed is enough):
    .\\db\\rebuild.ps1
    python -m pytest backend/tests -q

They create their own users and auctions, so they can run on any data,
but they do leave those rows behind (rebuild to clean up).
"""

import asyncio
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from backend.app.events import hub
from backend.app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:          # runs the lifespan: pool + listener
        yield c


def new_user(client, role="bidder", balance=1000):
    r = client.post("/users", json={"name": f"Test {role}", "email": f"{uuid.uuid4().hex}@test.local",
                                    "role": role, "balance": balance})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def new_auction(client, seller, seconds=3600, start=100, inc=10, **extra):
    cat = client.get("/categories").json()[0]["id"]
    body = {"seller_id": seller, "category_id": cat, "item_type": "electronics", "title": "Test lot",
            "start_price": start, "min_increment": inc,
            "ends_at": None, "duration_minutes": None, "subtype": {"brand": "Test"},
            "details": {"condition": "new", "weight_kg": 1.5, "dimensions": "10x10x10 cm"}, **extra}
    if "ends_at" not in extra or extra["ends_at"] is None:
        body["ends_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + seconds))
    r = client.post("/auctions", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["ok"]


def test_create_auction_has_subtype_and_details(client):
    a = new_auction(client, new_user(client, "seller"))
    assert a["status"] == "open" and a["item_type"] == "electronics"
    assert a["subtype"]["brand"] == "Test" and a["condition"] == "new"
    assert a["next_min_bid"] == 100 and a["snipe_window_seconds"] == 10 and a["extend_by_seconds"] == 30


def test_bidder_cannot_create_auction(client):
    cat = client.get("/categories").json()[0]["id"]
    r = client.post("/auctions", json={"seller_id": new_user(client), "category_id": cat,
                                       "item_type": "collectible", "title": "x", "start_price": 1,
                                       "min_increment": 1, "duration_minutes": 5})
    assert r.status_code == 422 and "not a seller" in r.json()["detail"]


def test_bid_flow_and_status_codes(client):
    seller, b1, b2 = new_user(client, "seller"), new_user(client), new_user(client)
    aid = new_auction(client, seller)["id"]
    bid = lambda who, amt: client.post(f"/auctions/{aid}/bids", json={"bidder_id": who, "amount": amt})

    r = bid(b1, 90);   assert r.status_code == 409 and r.json()["status"] == "too_low"
    r = bid(b1, 100);  assert r.status_code == 201 and r.json()["high_bidder"] == b1
    r = bid(b2, 105);  assert r.status_code == 409 and r.json()["status"] == "too_low"
    r = bid(b2, 5000); assert r.status_code == 409 and r.json()["status"] == "insufficient_funds"
    r = bid(seller, 200); assert r.json()["status"] == "seller_cannot_bid"
    r = bid(b2, 0);    assert r.status_code == 422 and r.json()["status"] == "invalid_amount"
    r = client.post("/auctions/99999999/bids", json={"bidder_id": b1, "amount": 1})
    assert r.status_code == 404

    r = bid(b2, 110);  assert r.status_code == 201
    assert client.get(f"/users/{b1}").json()["held_amount"] == 0
    assert client.get(f"/users/{b2}").json()["held_amount"] == 110

    # proxy: b1 sets a max; leads at one increment above 110
    r = client.post(f"/auctions/{aid}/max-bid", json={"bidder_id": b1, "max_amount": 300})
    assert r.status_code == 201 and r.json()["high_bid"] == 120 and r.json()["high_bidder"] == b1

    hist = client.get(f"/auctions/{aid}/history").json()          # nested (object-relational) form
    assert hist["bid_count"] == len(hist["history"]) >= 2
    assert float(hist["history"][0]["amount"]) == float(hist["high_bid"])
    assert client.get("/auctions/99999999/history").status_code == 404
    top = client.get(f"/auctions/{aid}/bids").json()
    assert top[0]["amount"] == 120 and top[0]["is_auto"]

    # close: not before the deadline unless forced; the winner pays
    r = client.post(f"/auctions/{aid}/close", json={"force": False})
    assert r.status_code == 409 and r.json()["status"] == "not_ended"
    r = client.post(f"/auctions/{aid}/close", json={"force": True})
    assert r.status_code == 200 and r.json()["status"] == "closed"
    assert client.get(f"/users/{b1}").json()["balance"] == 880
    assert client.get(f"/users/{seller}").json()["balance"] == 1120
    r = bid(b2, 500);  assert r.json()["status"] == "auction_closed"

    audit = client.get("/admin/audit", params={"auction_id": aid}).json()
    assert {"too_low", "insufficient_funds", "accepted", "closed"} <= {a["outcome"] for a in audit}


def test_wallet_rules(client):
    u = new_user(client, balance=100)
    assert client.post(f"/users/{u}/deposit", json={"amount": 50}).json()["status"] == "ok"
    r = client.post(f"/users/{u}/withdraw", json={"amount": 500})
    assert r.status_code == 409 and r.json()["status"] == "insufficient_funds"
    assert client.post(f"/users/{u}/withdraw", json={"amount": 150}).status_code == 200
    assert client.get(f"/users/{u}").json()["balance"] == 0


def test_duplicate_email_is_409(client):
    email = f"{uuid.uuid4().hex}@test.local"
    assert client.post("/users", json={"name": "a", "email": email}).status_code == 201
    r = client.post("/users", json={"name": "b", "email": email})
    assert r.status_code == 409


def test_isolation_header(client):
    seller, b = new_user(client, "seller"), new_user(client)
    aid = new_auction(client, seller)["id"]
    r = client.post(f"/auctions/{aid}/bids", json={"bidder_id": b, "amount": 100},
                    headers={"X-Isolation-Level": "serializable"})
    assert r.status_code == 201
    audit = client.get("/admin/audit", params={"auction_id": aid, "action": "place_bid"}).json()
    assert audit[0]["isolation_level"] == "serializable"
    r = client.post(f"/auctions/{aid}/bids", json={"bidder_id": b, "amount": 200},
                    headers={"X-Isolation-Level": "chaos"})
    assert r.status_code == 422


def test_anti_sniping_extends(client):
    seller, b = new_user(client, "seller"), new_user(client)
    aid = new_auction(client, seller, seconds=5)["id"]
    r = client.post(f"/auctions/{aid}/bids", json={"bidder_id": b, "amount": 100})
    assert r.status_code == 201 and r.json()["extended"]


def test_live_event_arrives_after_commit(client):
    seller, b = new_user(client, "seller"), new_user(client)
    aid = new_auction(client, seller)["id"]

    async def scenario():
        q = hub.subscribe()
        try:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, lambda: client.post(
                f"/auctions/{aid}/bids", json={"bidder_id": b, "amount": 100}))
            while True:
                event = await asyncio.wait_for(q.get(), timeout=5)
                if event["auction_id"] == aid:
                    return event
        finally:
            hub.unsubscribe(q)

    event = asyncio.run(scenario())
    assert event["type"] == "new_high_bid" and event["high_bidder"] == b


def test_invariants_and_panel(client):
    # not asserting ok: earlier naive lab runs may have left anomalies behind on purpose
    inv = client.get("/admin/invariants").json()
    assert set(inv) == {"ok", "summary", "violations"}
    snap = client.get("/admin/activity").json()
    assert "lock_waits" in snap and isinstance(snap["violations"], dict)


def test_lists(client):
    assert isinstance(client.get("/auctions", params={"status": "open", "limit": 5}).json(), list)
    cats = client.get("/categories").json()
    root = next(c for c in cats if c["parent_id"] is None)
    assert isinstance(client.get("/auctions", params={"category_id": root["id"]}).json(), list)


def test_simulator_run(client):
    r = client.post("/lab/runs", json={"mode": "safe", "bidders": 6, "rounds": 2})
    assert r.status_code == 202, r.text
    run_id = r.json()["id"]
    assert client.post("/lab/runs", json={"mode": "safe"}).status_code == 409   # one at a time
    for _ in range(100):
        run = client.get(f"/lab/runs/{run_id}").json()
        if run["status"] != "running":
            break
        time.sleep(0.1)
    assert run["status"] == "done", run
    assert run["result"]["attempts"] == 12 and run["result"]["violations"] == {}
