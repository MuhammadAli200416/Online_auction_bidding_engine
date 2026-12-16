"""Bulk test data for benchmarks and EXPLAIN ANALYZE (about 10k users, 50k items, 500k bids).

Usage (from the project folder, after db/rebuild):
    python db/seed/generate_bulk.py                       # full size
    python db/seed/generate_bulk.py --scale 0.1           # 10% for a quick try
    python db/seed/generate_bulk.py --dsn "host=localhost dbname=auction_db user=postgres"

Connection settings also come from the usual PGHOST / PGUSER / PGPASSWORD variables.

How it works, and why it does not call place_bid:
  * 500k calls to place_bid would take minutes and fill audit_log with a
    million trigger rows. Instead the script builds a CONSISTENT end state
    in Python and loads it with COPY, the fastest way into PostgreSQL.
  * "Consistent" means every invariant in auction_pkg.check_invariants()
    holds: bids strictly increase per auction and come before the
    deadline, closed auctions have the last bidder as winner, open
    auctions have exactly one hold (the leader's), and each wallet's
    held_amount equals the sum of its holds. The script runs the check
    at the end and fails if anything is off.
  * COPY cannot write GENERATED ALWAYS identity columns, so rows go to
    temporary tables first and are inserted with OVERRIDING SYSTEM VALUE,
    then each identity sequence is moved past the new ids.
  * The row-audit triggers are switched off during the load (and back on
    afterwards) so the audit log is not flooded; one 'bulk_load' row
    records the load instead.
  * Everything is one transaction: if anything fails, nothing is kept.
"""

import argparse
import random
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import psycopg
from faker import Faker

CATEGORY_TREE = {
    "Electronics": ["Phones", "Laptops", "Cameras", "Audio", "Consoles"],
    "Vehicles": ["Cars", "Motorbikes", "Bicycles"],
    "Collectibles": ["Coins", "Stamps", "Art", "Watches", "Antiques"],
}
TYPE_OF_ROOT = {"Electronics": "electronics", "Vehicles": "vehicle", "Collectibles": "collectible"}
CONDITIONS = ["new", "used", "refurbished", "good", "fair"]
RARITIES = ["common", "uncommon", "rare", "very_rare", "unique"]
TRIGGERS_OFF_DURING_LOAD = [("auctions", "auctions_audit"), ("auctions", "auctions_notify"),
                            ("bids", "bids_audit"), ("wallets", "wallets_audit")]
OPEN_SHARE = 0.10   # share of auctions still open; the rest are closed with a settled winner


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dsn", default="dbname=auction_db", help="libpq connection string")
    p.add_argument("--users", type=int, default=10_000)
    p.add_argument("--items", type=int, default=50_000, help="one auction per item")
    p.add_argument("--bids", type=int, default=500_000, help="approximate total")
    p.add_argument("--scale", type=float, default=1.0, help="multiplies users, items and bids")
    p.add_argument("--seed", type=int, default=42, help="random seed, for repeatable data")
    return p.parse_args()


def next_ids(cur, table, n):
    """Ids for n new rows, after whatever is already in the table."""
    cur.execute(f"SELECT COALESCE(max(id), 0) FROM {table}")
    start = cur.fetchone()[0] + 1
    return list(range(start, start + n))


def copy_rows(cur, table, columns, rows):
    """COPY rows into a temp clone of `table`, then INSERT with our own ids."""
    cols = ", ".join(columns)
    cur.execute(f"CREATE TEMP TABLE tmp_{table} (LIKE {table} INCLUDING DEFAULTS) ON COMMIT DROP")
    with cur.copy(f"COPY tmp_{table} ({cols}) FROM STDIN") as cp:
        for row in rows:
            cp.write_row(row)
    overriding = "OVERRIDING SYSTEM VALUE" if "id" in columns else ""
    cur.execute(f"INSERT INTO {table} ({cols}) {overriding} SELECT {cols} FROM tmp_{table}")
    if "id" in columns:
        cur.execute(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), (SELECT max(id) FROM {table}))")


def ensure_categories(cur):
    """Return {leaf_category_id: item_type}, creating the tree if needed."""
    for root, children in CATEGORY_TREE.items():
        cur.execute("INSERT INTO categories (name) SELECT %s WHERE NOT EXISTS "
                    "(SELECT 1 FROM categories WHERE name = %s AND parent_id IS NULL)", (root, root))
        cur.execute("SELECT id FROM categories WHERE name = %s AND parent_id IS NULL", (root,))
        root_id = cur.fetchone()[0]
        for child in children:
            cur.execute("INSERT INTO categories (name, parent_id) SELECT %s, %s WHERE NOT EXISTS "
                        "(SELECT 1 FROM categories WHERE name = %s AND parent_id = %s)",
                        (child, root_id, child, root_id))
    # every leaf, mapped to the item type of its top-level ancestor (recursive CTE)
    cur.execute("""
        WITH RECURSIVE tree AS (
            SELECT id, name AS root FROM categories WHERE parent_id IS NULL
            UNION ALL
            SELECT c.id, t.root FROM categories c JOIN tree t ON c.parent_id = t.id)
        SELECT t.id, t.root FROM tree t
        WHERE NOT EXISTS (SELECT 1 FROM categories c WHERE c.parent_id = t.id)""")
    return {cid: TYPE_OF_ROOT[root] for cid, root in cur.fetchall() if root in TYPE_OF_ROOT}


def money(x):
    return Decimal(x).quantize(Decimal("0.01"))


def main():
    args = parse_args()
    n_users = max(20, int(args.users * args.scale))
    n_items = max(10, int(args.items * args.scale))
    n_bids = int(args.bids * args.scale)
    rnd = random.Random(args.seed)
    fake = Faker()
    Faker.seed(args.seed)
    t0 = time.perf_counter()

    with psycopg.connect(args.dsn) as conn, conn.cursor() as cur:
        now = datetime.now(timezone.utc)
        leaves = ensure_categories(cur)
        leaf_ids = list(leaves)

        # ---- users ----------------------------------------------------------
        user_ids = next_ids(cur, "users", n_users)
        n_sellers = max(2, n_users // 20)                  # 5% sellers
        sellers, bidders = user_ids[:n_sellers], user_ids[n_sellers:]
        seller_set = set(sellers)
        tag = f"b{user_ids[0]}"                            # keeps emails unique across runs
        users = [(uid, fake.name(), f"{tag}.{uid}@bulk.test",
                  "seller" if uid in seller_set else "bidder",
                  now - timedelta(days=rnd.randint(30, 400)))
                 for uid in user_ids]
        copy_rows(cur, "users", ["id", "name", "email", "role", "created_at"], users)
        print(f"users      {len(users):>9,}")

        # ---- items and subtypes ---------------------------------------------
        item_ids = next_ids(cur, "items", n_items)
        items, electronics, vehicles, collectibles = [], [], [], []
        for iid in item_ids:
            cat = rnd.choice(leaf_ids)
            itype = leaves[cat]
            details = (rnd.choice(CONDITIONS), money(rnd.uniform(0.01, 1500 if itype == "vehicle" else 20)), None)
            items.append((iid, rnd.choice(sellers), cat, itype,
                          fake.catch_phrase()[:80], fake.sentence(nb_words=12), details))
            if itype == "electronics":
                electronics.append((iid, fake.company().split()[0], fake.bothify("??-###").upper(), rnd.choice([0, 3, 6, 12, 24])))
            elif itype == "vehicle":
                vehicles.append((iid, fake.last_name(), fake.word().title(), rnd.randint(1990, 2026),
                                 rnd.randint(0, 300_000), fake.unique.bothify("VIN#############")))
            else:
                collectibles.append((iid, f"{rnd.randint(185, 202)}0s", rnd.choice(RARITIES), rnd.random() < 0.3))
        # the composite column goes through a text cast: (condition,weight,dimensions)
        cur.execute("CREATE TEMP TABLE tmp_items (id bigint, seller_id bigint, category_id bigint, item_type item_type, "
                    "title text, description text, details text) ON COMMIT DROP")
        with cur.copy("COPY tmp_items FROM STDIN") as cp:
            for i in items:
                cond, w, _ = i[6]
                cp.write_row(i[:6] + (f"({cond},{w},)",))
        cur.execute("INSERT INTO items (id, seller_id, category_id, item_type, title, description, details) "
                    "OVERRIDING SYSTEM VALUE SELECT id, seller_id, category_id, item_type, title, description, "
                    "details::item_details FROM tmp_items")
        cur.execute("SELECT setval(pg_get_serial_sequence('items', 'id'), (SELECT max(id) FROM items))")
        copy_rows(cur, "electronics_items", ["item_id", "brand", "model", "warranty_months"], electronics)
        copy_rows(cur, "vehicle_items", ["item_id", "make", "model", "year", "mileage_km", "vin"], vehicles)
        copy_rows(cur, "collectible_items", ["item_id", "era", "rarity", "certified"], collectibles)
        print(f"items      {len(items):>9,}  ({len(electronics):,} electronics, {len(vehicles):,} vehicles, "
              f"{len(collectibles):,} collectibles)")

        # ---- auctions and bids ----------------------------------------------
        auction_ids = next_ids(cur, "auctions", n_items)
        cur.execute("SELECT COALESCE(max(id), 0) FROM bids")
        bid_id = cur.fetchone()[0]
        avg_bids = n_bids / n_items
        auctions, bids, holds, proxies = [], [], [], []
        held = {}                                            # user -> held amount
        for aid, item in zip(auction_ids, items):
            iid, seller, itype = item[0], item[1], item[3]
            base = {"vehicle": 200_000, "electronics": 5_000, "collectible": 1_000}[itype]
            start_price = money(base * rnd.uniform(0.2, 5))
            inc = money(max(1, round(float(start_price) * rnd.choice([0.01, 0.02, 0.05]))))
            is_open = rnd.random() < OPEN_SHARE
            starts = now - timedelta(days=rnd.uniform(1, 60) if not is_open else rnd.uniform(0.1, 3))
            ends = (now + timedelta(hours=rnd.uniform(1, 168))) if is_open \
                else starts + timedelta(days=rnd.uniform(1, 7))
            if not is_open and ends > now - timedelta(minutes=5):
                ends = now - timedelta(minutes=5)
            k = min(int(rnd.expovariate(1 / avg_bids)) if avg_bids > 0 else 0, 200)

            # k strictly increasing bids, by alternating bidders, all before the deadline
            last_bid_time = min(ends, now) - timedelta(seconds=1)
            span = (last_bid_time - starts).total_seconds()
            times = sorted(rnd.uniform(0, span) for _ in range(k))
            price, leader = None, None
            for t in times:
                price = start_price if price is None else price + inc * rnd.randint(1, 4)
                bidder = rnd.choice(bidders)
                while bidder == leader:
                    bidder = rnd.choice(bidders)
                leader = bidder
                bid_id += 1
                bids.append((bid_id, aid, bidder, price, False, starts + timedelta(seconds=t)))

            closed = not is_open
            auctions.append((aid, iid, start_price, inc, price, leader, starts, ends,
                             "closed" if closed else "open",
                             leader if closed else None, price if closed else None,
                             ends + timedelta(seconds=rnd.uniform(0, 60)) if closed else None,
                             starts - timedelta(minutes=1)))
            if is_open and leader is not None:
                holds.append((leader, aid, price, bids[-1][5]))
                held[leader] = held.get(leader, Decimal(0)) + price
                if rnd.random() < 0.2:                       # some leaders have a proxy above the price
                    proxies.append((aid, leader, price + inc * rnd.randint(1, 10), bids[-1][5], bids[-1][5]))

        # turn the row-audit triggers off during the load (back on below)
        # (and the live-feed NOTIFY trigger, or 50k "auction_created" events would go out)
        for table, trigger in TRIGGERS_OFF_DURING_LOAD:
            cur.execute(f"ALTER TABLE {table} DISABLE TRIGGER {trigger}")
        copy_rows(cur, "auctions", ["id", "item_id", "start_price", "min_increment", "current_high_bid",
                                    "current_high_bidder", "starts_at", "ends_at", "status", "winner_id",
                                    "final_price", "closed_at", "created_at"], auctions)
        n_open = sum(1 for a in auctions if a[8] == "open")
        print(f"auctions   {len(auctions):>9,}  ({n_open:,} open)")

        # Store bids in the order they "arrived" (by time), as a live system would.
        # Bids of one auction end up scattered over many pages; that is what makes
        # CLUSTER worth measuring later. Order within each auction is unchanged.
        first_id = bids[0][0] if bids else 1
        bids.sort(key=lambda b: b[5])
        bids = [(first_id + i,) + b[1:] for i, b in enumerate(bids)]
        copy_rows(cur, "bids", ["id", "auction_id", "bidder_id", "amount", "is_auto", "created_at"], bids)
        print(f"bids       {len(bids):>9,}")

        # ---- wallets, holds, proxies ------------------------------------------
        # balance covers what the user holds plus some free money
        wallets = [(uid, held.get(uid, Decimal(0)) + money(rnd.uniform(10_000, 5_000_000)), held.get(uid, Decimal(0)))
                   for uid in user_ids]
        copy_rows(cur, "wallets", ["user_id", "balance", "held_amount"], wallets)
        copy_rows(cur, "holds", ["user_id", "auction_id", "amount", "created_at"], holds)
        copy_rows(cur, "proxy_bids", ["auction_id", "bidder_id", "max_amount", "created_at", "placed_at"], proxies)
        for table, trigger in TRIGGERS_OFF_DURING_LOAD:
            cur.execute(f"ALTER TABLE {table} ENABLE TRIGGER {trigger}")
        print(f"holds      {len(holds):>9,}\nproxy bids {len(proxies):>9,}")

        cur.execute("SELECT auction_pkg._log('bulk_load', NULL, NULL, NULL, 'done', NULL, %s::jsonb)",
                    (f'{{"users": {len(users)}, "items": {len(items)}, "bids": {len(bids)}, "seed": {args.seed}}}',))

        # ---- verify before committing ------------------------------------------
        cur.execute("SELECT invariant, count(*) FROM auction_pkg.check_invariants() GROUP BY 1")
        bad = cur.fetchall()
        if bad:
            conn.rollback()
            sys.exit(f"invariant violations, nothing loaded: {bad}")
        conn.commit()

        # fresh statistics, so the planner sees the real table sizes
        conn.autocommit = True
        cur.execute("ANALYZE")
    print(f"done in {time.perf_counter() - t0:.1f} s, all invariants hold")


if __name__ == "__main__":
    main()
