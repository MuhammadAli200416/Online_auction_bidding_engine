"""Indexing and query-processing experiments (phase 4 of the brief).

Run after loading the bulk data (db/seed/generate_bulk.py):
    python lab/query_lab.py                      # writes docs/results/indexing_report.md and .json
    python lab/query_lab.py --repeat 3           # faster

Every experiment runs inside a transaction that is ROLLED BACK, so the
database is exactly the same afterwards. In PostgreSQL even DROP INDEX
and CLUSTER are transactional, which makes "before/after" easy:
    BEGIN; DROP INDEX ...; EXPLAIN ANALYZE ...; ROLLBACK;   -- index is back
(While such a transaction runs it holds a strong lock on the table, so do
not run this during a lab run or a demo.)

Four experiments:
  1. EXPLAIN ANALYZE of the four key queries without and with their index.
  2. CLUSTER bids by auction: how many pages one query has to touch.
  3. Join algorithms: force nested loop, hash join and merge join for two
     leaderboard queries, and compare with the textbook cost formulas.
  4. The price of indexes: insert speed with 0, 1 and 3 indexes.

CONCEPT: EXPLAIN ANALYZE runs the query and shows the plan the optimizer
chose, with real times and row counts. BUFFERS adds how many 8 KB pages
were read (from cache = "hit", from disk = "read"); page counts do not
depend on caching, so they are the fairest before/after measure.
"""

import argparse
import json
import math
import statistics
import time
from datetime import datetime
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dsn", default="dbname=auction_db")
    p.add_argument("--repeat", type=int, default=5, help="runs per measurement; the median is reported")
    p.add_argument("--out", type=Path, default=ROOT / "docs" / "results" / "indexing_report")
    return p.parse_args()


# ---- helpers -------------------------------------------------------------------

def walk(node):
    yield node
    for child in node.get("Plans", []):
        yield from walk(child)


def explain(cur, sql, params, repeat):
    """Median execution time over `repeat` runs, plus the last plan."""
    times, plan = [], None
    for _ in range(repeat):
        cur.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + sql, params)
        plan = cur.fetchone()[0][0]
        times.append(plan["Execution Time"])
    root = plan["Plan"]
    nodes = []
    for n in walk(root):
        label = n["Node Type"]
        if n.get("Index Name"):
            label += f" ({n['Index Name']})"
        nodes.append(label)
    return {
        "ms": round(statistics.median(times), 3),
        "planning_ms": round(plan["Planning Time"], 3),
        "cost": root["Total Cost"],
        "pages": root.get("Shared Hit Blocks", 0) + root.get("Shared Read Blocks", 0),
        "rows": root["Actual Rows"],
        "nodes": nodes,
        "text": None,
    }


def plan_text(cur, sql, params):
    cur.execute("EXPLAIN (ANALYZE, BUFFERS, COSTS ON) " + sql, params)
    return "\n".join(r[0] for r in cur.fetchall())


def rel_stats(cur, name):
    cur.execute("SELECT relpages, reltuples::bigint, pg_relation_size(%s::regclass) FROM pg_class WHERE relname = %s",
                (name, name))
    pages, tuples, size = cur.fetchone()
    return {"pages": pages, "tuples": tuples, "bytes": size}


# ---- 1. indexes on/off ------------------------------------------------------------

def index_experiments(conn, repeat):
    cur = conn.cursor()
    cur.execute("SELECT auction_id FROM bids GROUP BY 1 ORDER BY count(*) DESC LIMIT 1")
    busy_auction = cur.fetchone()[0]
    cur.execute("SELECT bidder_id FROM bids GROUP BY 1 ORDER BY count(*) DESC LIMIT 1")
    busy_bidder = cur.fetchone()[0]
    conn.rollback()

    queries = [
        ("Top bids for an auction", "bids_auction_amount_idx",
         "SELECT bidder_id, amount FROM bids WHERE auction_id = %s ORDER BY amount DESC LIMIT 10",
         (busy_auction,), None),
        ("Auctions ending soon", "auctions_open_ends_at_idx",
         "SELECT id, ends_at FROM auctions WHERE status = 'open' AND ends_at < now() + interval '2 hours' "
         "ORDER BY ends_at LIMIT 20", None, None),
        ("A user's bid history", "bids_bidder_time_idx",
         "SELECT auction_id, amount, created_at FROM bids WHERE bidder_id = %s ORDER BY created_at DESC LIMIT 50",
         (busy_bidder,), None),
        # the bulk load writes no audit rows, so this one adds 300k synthetic rows first (rolled back)
        ("Audit log for one auction", "audit_log_auction_at_idx",
         "SELECT id, action, outcome, at FROM audit_log WHERE auction_id = %s ORDER BY at",
         (busy_auction,),
         "INSERT INTO audit_log (auction_id, user_id, action, outcome, at) "
         "SELECT (random() * 50000)::int, (random() * 10000)::int, 'place_bid', 'accepted', "
         "clock_timestamp() - random() * interval '30 days' FROM generate_series(1, 300000); "
         "ANALYZE audit_log"),
    ]
    results = []
    for title, index, sql, params, prep in queries:
        row = {"query": title, "index": index, "sql": sql}
        for phase in ("without", "with"):
            if prep:
                cur.execute(prep)
            if phase == "without":
                cur.execute(f"DROP INDEX {index}")        # transactional: comes back on ROLLBACK
            row[phase] = explain(cur, sql, params, repeat)
            row[phase]["text"] = plan_text(cur, sql, params)
            conn.rollback()
        row["speedup"] = round(row["without"]["ms"] / max(row["with"]["ms"], 1e-3), 1)
        results.append(row)

    # partial vs full index on ends_at: same job, different size
    cur.execute("CREATE INDEX tmp_full_ends_at ON auctions (ends_at)")
    cur.execute("SELECT pg_relation_size('tmp_full_ends_at'), pg_relation_size('auctions_open_ends_at_idx')")
    full, partial = cur.fetchone()
    conn.rollback()
    return results, {"full_bytes": full, "partial_bytes": partial}


# ---- 2. CLUSTER -----------------------------------------------------------------------

def cluster_experiment(conn, repeat):
    cur = conn.cursor()
    cur.execute("SELECT array_agg(id) FROM (SELECT id FROM auctions ORDER BY random() LIMIT 200) s")
    ids = cur.fetchone()[0]
    # bidder_id and created_at are not in the index, so every matching row must be read from the table
    # itself; that is where physical order matters (an index-only scan would not show it)
    sql = "SELECT auction_id, bidder_id, amount, created_at FROM bids WHERE auction_id = ANY(%s)"
    out = {"sql": sql, "auctions": len(ids)}
    for phase in ("before", "after"):
        if phase == "after":
            cur.execute("CLUSTER bids USING bids_auction_amount_idx")   # rewrites the table in index order
            cur.execute("ANALYZE bids")
        cur.execute("SELECT correlation FROM pg_stats WHERE tablename = 'bids' AND attname = 'auction_id'")
        corr = cur.fetchone()[0]
        out[phase] = explain(cur, sql, (ids,), repeat)
        out[phase]["correlation"] = round(corr, 4)
        out[phase]["text"] = plan_text(cur, sql, (ids,))
    conn.rollback()                                                       # table back to arrival order
    out["page_ratio"] = round(out["before"]["pages"] / max(out["after"]["pages"], 1), 1)
    return out


# ---- 3. join algorithms ------------------------------------------------------------------

FORCE = {
    "Nested loop": "SET LOCAL enable_hashjoin = off; SET LOCAL enable_mergejoin = off",
    "Hash join": "SET LOCAL enable_nestloop = off; SET LOCAL enable_mergejoin = off",
    "Merge join": "SET LOCAL enable_nestloop = off; SET LOCAL enable_hashjoin = off",
}
JOIN_NODES = {"Nested Loop", "Hash Join", "Merge Join"}


def textbook(r, s, n_r, mem_pages, index_height):
    """Block-transfer estimates from the textbook formulas (Silberschatz et al., ch. 15).
    r = outer (larger) relation, s = inner relation; b = pages, n = tuples."""
    b_r, b_s = r["pages"], s["pages"]

    def sort_cost(b):              # external merge sort, 2b(ceil(log_{M-1}(b/M)) + 1)
        if b <= mem_pages:
            return 0
        return 2 * b * (math.ceil(math.log(b / mem_pages, mem_pages - 1)) + 1)

    return {
        "Nested loop": {"block": b_r * b_s + b_r, "indexed": b_r + n_r * (index_height + 1)},
        "Hash join": {"in_memory": b_r + b_s, "partitioned": 3 * (b_r + b_s)},
        "Merge join": {"sorted": b_r + b_s, "with_sort": b_r + b_s + sort_cost(b_r) + sort_cost(b_s)},
    }


def join_experiments(conn, repeat):
    cur = conn.cursor()
    cur.execute("SELECT setting::int * 1024 / 8192 FROM pg_settings WHERE name = 'work_mem'")
    mem_pages = cur.fetchone()[0]
    conn.rollback()
    joins = [
        ("Top sellers by revenue (auctions ⋈ items)", "auctions", "items",
         "SELECT i.seller_id, count(*) AS sold, sum(a.final_price) AS revenue "
         "FROM auctions a JOIN items i ON i.id = a.item_id "
         "WHERE a.winner_id IS NOT NULL GROUP BY i.seller_id ORDER BY revenue DESC LIMIT 10"),
        ("Most active bidders on open auctions (bids ⋈ auctions)", "bids", "auctions",
         "SELECT b.bidder_id, count(*) AS bids FROM bids b JOIN auctions a ON a.id = b.auction_id "
         "WHERE a.status = 'open' GROUP BY b.bidder_id ORDER BY bids DESC LIMIT 10"),
    ]
    out = []
    for title, outer, inner, sql in joins:
        r, s = rel_stats(cur, outer), rel_stats(cur, inner)
        # B+-tree height on the inner key: about log_fanout(n), fanout of a bigint index page ~ 370
        height = max(1, math.ceil(math.log(max(s["tuples"], 2), 370)))
        entry = {"query": title, "sql": sql, "outer": {"name": outer, **r}, "inner": {"name": inner, **s},
                 "work_mem_pages": mem_pages, "index_height": height,
                 "textbook": textbook(r, s, r["tuples"], mem_pages, height), "methods": {}}
        cur.execute("EXPLAIN (FORMAT JSON) " + sql)
        entry["optimizer_choice"] = next((n["Node Type"] for n in walk(cur.fetchone()[0][0]["Plan"])
                                          if n["Node Type"] in JOIN_NODES), None)
        for method, settings in FORCE.items():
            cur.execute(settings)
            res = explain(cur, sql, None, repeat)
            res["join_node"] = next((n for n in res["nodes"] if n.split(" (")[0] in JOIN_NODES), None)
            res["text"] = plan_text(cur, sql, None)
            entry["methods"][method] = res
            conn.rollback()
        out.append(entry)
    return out


# ---- 4. write cost of indexes ----------------------------------------------------------

def write_cost(conn, rows=100_000):
    cur = conn.cursor()
    variants = [
        ("no index", []),
        ("primary key only", ["ALTER TABLE bench_bids ADD PRIMARY KEY (id)"]),
        ("primary key + 2 secondary (as on bids)", [
            "ALTER TABLE bench_bids ADD PRIMARY KEY (id)",
            "CREATE INDEX ON bench_bids (auction_id, amount DESC)",
            "CREATE INDEX ON bench_bids (bidder_id, created_at)"]),
    ]
    out = []
    for name, ddl in variants:
        cur.execute("CREATE TABLE bench_bids (id bigint, auction_id bigint, bidder_id bigint, "
                    "amount numeric(12,2), is_auto boolean, created_at timestamptz)")
        for d in ddl:
            cur.execute(d)
        t0 = time.perf_counter()
        cur.execute("INSERT INTO bench_bids SELECT id, auction_id, bidder_id, amount, is_auto, created_at "
                    "FROM bids ORDER BY id LIMIT %s", (rows,))
        ms = (time.perf_counter() - t0) * 1000
        out.append({"variant": name, "rows": rows, "ms": round(ms, 1), "rows_per_s": round(rows / ms * 1000)})
        conn.rollback()
    return out


# ---- report ---------------------------------------------------------------------------------

def kb(b):
    return f"{b / 1024:,.0f} KB"


def report_md(res):
    L = []
    w = L.append
    w("# Indexing and query-processing results\n")
    w(f"Generated {res['generated']} by `python lab/query_lab.py` on PostgreSQL {res['server']}. "
      f"Data: {res['tables']['bids']['tuples']:,} bids ({res['tables']['bids']['pages']:,} pages), "
      f"{res['tables']['auctions']['tuples']:,} auctions, {res['tables']['items']['tuples']:,} items. "
      f"Times are the median of {res['repeat']} runs, from a warm cache. "
      "Pages = 8 KB buffers touched (hit + read), which does not depend on caching.\n")

    w("## 1. Key queries without and with their index\n")
    w("| Query | Index | Without: plan | ms | pages | With: plan | ms | pages | Faster |")
    w("| --- | --- | --- | ---: | ---: | --- | ---: | ---: | ---: |")
    for q in res["indexes"]:
        a, b = q["without"], q["with"]
        w(f"| {q['query']} | `{q['index']}` | {a['nodes'][0]} → {a['nodes'][-1]} | {a['ms']} | {a['pages']:,} "
          f"| {' → '.join(dict.fromkeys(b['nodes']))} | {b['ms']} | {b['pages']:,} | {q['speedup']}× |")
    p = res["partial_index"]
    w(f"\nPartial index: `auctions(ends_at) WHERE status = 'open'` is {kb(p['partial_bytes'])}; the same index on "
      f"all auctions would be {kb(p['full_bytes'])}. It only holds open auctions, so it stays small as auctions close.\n")
    for q in res["indexes"]:
        w(f"<details><summary>Plans: {q['query']}</summary>\n\n```sql\n{q['sql']}\n```\n\nWithout index:\n```\n"
          f"{q['without']['text']}\n```\nWith index:\n```\n{q['with']['text']}\n```\n</details>\n")

    c = res["cluster"]
    w("## 2. CLUSTER bids by auction\n")
    w(f"Bids are stored in arrival order, so one auction's bids are scattered over many pages "
      f"(correlation of `auction_id` with physical order: {c['before']['correlation']}). "
      f"`CLUSTER bids USING bids_auction_amount_idx` rewrites the table in index order "
      f"(correlation {c['after']['correlation']}).\n")
    w("| Fetch all bids of 200 random auctions | Plan | ms | pages |")
    w("| --- | --- | ---: | ---: |")
    for ph in ("before", "after"):
        x = c[ph]
        w(f"| {ph} CLUSTER | {' → '.join(dict.fromkeys(x['nodes']))} | {x['ms']} | {x['pages']:,} |")
    w(f"\nAfter clustering the same query touches {c['page_ratio']}× fewer pages. CLUSTER is a one-time rewrite: "
      "new bids are appended at the end again, so it has to be repeated, and it locks the table while it runs.\n")
    w(f"<details><summary>Plans</summary>\n\nBefore:\n```\n{c['before']['text']}\n```\nAfter:\n```\n"
      f"{c['after']['text']}\n```\n</details>\n")

    w("## 3. Join algorithms\n")
    w("Each join forced with the planner switches (`SET LOCAL enable_hashjoin = off` and so on). "
      "Textbook estimates are block transfers (Silberschatz et al., Database System Concepts, ch. 15): "
      "block nested loop b_r·b_s + b_r; indexed nested loop b_r + n_r·c (c = B+-tree height + 1); "
      "hash join b_r + b_s in memory, 3(b_r + b_s) when partitioned; merge join b_r + b_s plus external sort cost "
      "if the inputs are not already sorted. PostgreSQL's cost unit is close to one sequential page read.\n")
    for j in res["joins"]:
        o, i, t = j["outer"], j["inner"], j["textbook"]
        w(f"### {j['query']}\n")
        w(f"Outer `{o['name']}`: {o['pages']:,} pages, {o['tuples']:,} rows. Inner `{i['name']}`: {i['pages']:,} pages, "
          f"{i['tuples']:,} rows. work_mem = {j['work_mem_pages']} pages. The optimizer picks **{j['optimizer_choice']}** "
          "on its own.\n")
        w("| Method | Join node used | ms | pages | Planner cost | Textbook (block transfers) |")
        w("| --- | --- | ---: | ---: | ---: | --- |")
        tb = {
            "Nested loop": f"block {t['Nested loop']['block']:,}; indexed {t['Nested loop']['indexed']:,}",
            "Hash join": f"in memory {t['Hash join']['in_memory']:,}; partitioned {t['Hash join']['partitioned']:,}",
            "Merge join": f"sorted {t['Merge join']['sorted']:,}; with sort {t['Merge join']['with_sort']:,}",
        }
        for m, x in j["methods"].items():
            w(f"| {m} | {x['join_node']} | {x['ms']} | {x['pages']:,} | {x['cost']:,.0f} | {tb[m]} |")
        w("")
        for m, x in j["methods"].items():
            w(f"<details><summary>{m} plan</summary>\n\n```\n{x['text']}\n```\n</details>\n")

    w("**Reading the join numbers.** The textbook formulas are worst cases for a fixed outer and inner relation. "
      "The optimizer is free to filter first (for example only open auctions) and to put the smaller input on the "
      "outer side of a nested loop with an index on the inner side, so a forced nested loop can touch far fewer "
      "pages than b_r·b_s. The hash join's page count is close to b_r + b_s, the in-memory case, because the "
      "build side fits in work_mem. Merge join pays for sorting an input that is not already in key order, unless "
      "an index provides that order. Planner cost is in the optimizer's own units (about one sequential page read), "
      "and it is what the optimizer compares when it picks a plan on its own.\n")
    w("## 4. What indexes cost on writes\n")
    w("| Table with | Rows inserted | ms | Rows per second |")
    w("| --- | ---: | ---: | ---: |")
    for x in res["write_cost"]:
        w(f"| {x['variant']} | {x['rows']:,} | {x['ms']:,} | {x['rows_per_s']:,} |")
    base = res["write_cost"][0]["ms"]
    w(f"\nEvery index must be updated on every insert. With the three indexes `bids` has, inserting is "
      f"{res['write_cost'][-1]['ms'] / base:.1f}× slower than into a bare table. "
      "In a bid-heavy system, only keep the indexes that a real query needs.\n")
    return "\n".join(L)


def main():
    args = parse_args()
    t0 = time.perf_counter()
    with psycopg.connect(args.dsn) as conn:
        cur = conn.cursor()
        cur.execute("SHOW server_version")
        server = cur.fetchone()[0]
        cur.execute("ANALYZE")
        conn.commit()
        tables = {t: rel_stats(cur, t) for t in ("bids", "auctions", "items", "audit_log")}
        conn.rollback()
        if tables["bids"]["tuples"] < 10_000:
            raise SystemExit("too little data for meaningful plans: run db/seed/generate_bulk.py first")
        print("1/4 indexes on and off ...")
        idx, partial = index_experiments(conn, args.repeat)
        print("2/4 CLUSTER ...")
        clu = cluster_experiment(conn, args.repeat)
        print("3/4 join algorithms ...")
        joins = join_experiments(conn, max(1, args.repeat // 2))
        print("4/4 write cost ...")
        wc = write_cost(conn)

    res = {"generated": datetime.now().strftime("%Y-%m-%d %H:%M"), "server": server.split()[0], "repeat": args.repeat,
           "tables": tables, "indexes": idx, "partial_index": partial, "cluster": clu, "joins": joins,
           "write_cost": wc}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.with_suffix(".json").write_text(json.dumps(res, indent=2, default=str))
    args.out.with_suffix(".md").write_text(report_md(res), encoding="utf-8")

    for q in idx:
        print(f"  {q['query']:<28} {q['without']['ms']:>9} ms -> {q['with']['ms']:>7} ms  ({q['speedup']}x)")
    print(f"  CLUSTER: {clu['before']['pages']} -> {clu['after']['pages']} pages ({clu['page_ratio']}x fewer)")
    for j in joins:
        print(f"  {j['query']}: optimizer picks {j['optimizer_choice']}; "
              + ", ".join(f"{m} {x['ms']} ms" for m, x in j["methods"].items()))
    print("  inserts: " + ", ".join(f"{x['variant']} {x['ms']} ms" for x in wc))
    print(f"wrote {args.out.with_suffix('.md')} in {time.perf_counter() - t0:.0f} s")


if __name__ == "__main__":
    main()
