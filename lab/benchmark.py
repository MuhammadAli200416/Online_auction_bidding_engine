"""Benchmark: every concurrency strategy at every isolation level, under the same load.

    python lab/benchmark.py                      # 3 measured runs per config (+1 warm-up), about 2 minutes
    python lab/benchmark.py --runs 5 --bidders 40
    python lab/benchmark.py --dsn "dbname=auction_db"

Writes docs/results/benchmark_report.md, benchmark.json and three SVG charts.

Method (brief section 9): same data, same load for every configuration
(crowd scenario: N bidders x R rounds on A auctions, all firing at a
barrier), one warm-up run per configuration that is thrown away, then
several measured runs, interleaved (run 1 of every config, then run 2 ...)
so that slow drift of the machine hits every config equally. Only one
thing changes between configs: the procedure or the isolation level.

Strategies:
  naive        place_bid_naive: no locks (the unsafe baseline)
  pessimistic  place_bid: SELECT ... FOR UPDATE on the auction row
  optimistic   place_bid_optimistic: read the version, validate before writing, retry
"Serializable with retry" is the naive row at Serializable: no locks in the
code, PostgreSQL detects the conflicts and the harness retries.

Metrics: invariant violations, throughput (bid attempts per second, retries
included in the time), p50/p95 latency of one bid including its retries,
retries per 1,000 bids (deadlocks, serialization failures and version
conflicts), gave up (still failing after the last retry), and lock-wait time
(pg_stat_activity sampled every 10 ms).

Needs bidders with free money: run db/seed/generate_bulk.py first. Naive
runs leave their bidders in violation, and later runs skip those bidders.
"""

import argparse
import json
import math
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from lab.bidding_war import LabError, run_war  # noqa: E402

STRATEGIES = [("naive", "naive"), ("pessimistic", "safe"), ("optimistic", "optimistic")]
ISOLATIONS = [("Read Committed", "read_committed"), ("Repeatable Read", "repeatable_read"),
              ("Serializable", "serializable")]
COLORS = ["#257de0", "#f47230", "#00b894"]          # categorical slots 1-3, validated palette
INK, INK2, GRID = "#191919", "#666666", "#e5e5e5"


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dsn", default="dbname=auction_test")
    p.add_argument("--runs", type=int, default=3, help="measured runs per configuration")
    p.add_argument("--warmup", type=int, default=1, help="warm-up runs per configuration (not counted)")
    p.add_argument("--bidders", type=int, default=30)
    p.add_argument("--auctions", type=int, default=3)
    p.add_argument("--rounds", type=int, default=5)
    p.add_argument("--retries", type=int, default=5)
    p.add_argument("--out", type=Path, default=ROOT / "docs" / "results")
    return p.parse_args()


def mean(xs):
    return statistics.fmean(xs) if xs else 0.0


def sd(xs):
    return statistics.stdev(xs) if len(xs) > 1 else 0.0


def summarize(runs):
    n_att = [r["attempts"] for r in runs]
    aborts = [sum(v for k, v in r["errors"].items() if k in ("DeadlockDetected", "SerializationFailure"))
              for r in runs]
    return {
        "runs": len(runs),
        "violations": mean([sum(r["violations"].values()) for r in runs]),
        "throughput": mean([r["throughput_per_s"] for r in runs]),
        "throughput_sd": sd([r["throughput_per_s"] for r in runs]),
        "p50": mean([r["latency_ms"]["p50"] for r in runs]),
        "p95": mean([r["latency_ms"]["p95"] for r in runs]),
        "p95_sd": sd([r["latency_ms"]["p95"] for r in runs]),
        "retries_per_1000": mean([r["retries_per_1000"] for r in runs]),
        "aborts_per_1000": mean([1000 * a / n for a, n in zip(aborts, n_att) if n]),
        "deadlocks": mean([r["errors"].get("DeadlockDetected", 0) for r in runs]),
        "version_conflicts": mean([r["errors"].get("VersionConflict", 0) for r in runs]),
        "gave_up": mean([r["statuses"].get("gave_up", 0) + r["statuses"].get("error", 0) for r in runs]),
        "lock_wait_ms": mean([r["lock_wait_ms"] for r in runs]),
    }


# ------------------------------------------------------------------ charts

def bar_chart(title, unit, values, fmt="{:.0f}"):
    """Grouped bars: one group per strategy, one bar per isolation level."""
    W, H, left, right, top, bottom = 680, 330, 64, 16, 74, 40
    pw, ph = W - left - right, H - top - bottom
    vmax = max([v for row in values for v in row] + [1e-9])
    raw = vmax / 4                                   # 4 gridlines above the baseline
    mag = 10 ** math.floor(math.log10(raw)) if raw >= 1 else 1
    tick = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    top_val = tick * 4
    y = lambda v: top + ph - ph * v / top_val  # noqa: E731
    g_w = pw / len(STRATEGIES)
    bar_w, gap = min(44, (g_w - 40) / 3), 2
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" '
           f'font-family="system-ui, -apple-system, Segoe UI, sans-serif">',
           f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
           f'<text x="{left}" y="24" font-size="15" font-weight="600" fill="{INK}">{title}</text>',
           f'<text x="{left}" y="42" font-size="12" fill="{INK2}">{unit}</text>']
    lx = left
    for (name, _), c in zip(ISOLATIONS, COLORS):
        out.append(f'<rect x="{lx}" y="53" width="10" height="10" rx="2" fill="{c}"/>'
                   f'<text x="{lx + 15}" y="62" font-size="12" fill="{INK}">{name}</text>')
        lx += 15 + 7.2 * len(name) + 18
    for i in range(5):
        v = tick * i
        yy = y(v)
        out.append(f'<line x1="{left}" x2="{W - right}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="{GRID}" '
                   f'stroke-width="1"/>')
        out.append(f'<text x="{left - 8}" y="{yy + 4:.1f}" font-size="11" fill="{INK2}" text-anchor="end">'
                   f'{fmt.format(v)}</text>')
    for gi, (label, _) in enumerate(STRATEGIES):
        gx = left + gi * g_w + (g_w - (3 * bar_w + 2 * gap)) / 2
        for si in range(3):
            v = values[gi][si]
            x0, y0, y1 = gx + si * (bar_w + gap), y(v), y(0)
            h = y1 - y0
            if h > 0.5:
                r = min(4, h, bar_w / 2)     # rounded data end, square at the baseline
                out.append(f'<path d="M{x0:.1f},{y1:.1f} V{y0 + r:.1f} Q{x0:.1f},{y0:.1f} {x0 + r:.1f},{y0:.1f} '
                           f'H{x0 + bar_w - r:.1f} Q{x0 + bar_w:.1f},{y0:.1f} {x0 + bar_w:.1f},{y0 + r:.1f} '
                           f'V{y1:.1f} Z" fill="{COLORS[si]}"><title>{label}, {ISOLATIONS[si][0]}: '
                           f'{fmt.format(v)}</title></path>')
            out.append(f'<text x="{x0 + bar_w / 2:.1f}" y="{y0 - 5:.1f}" font-size="10.5" fill="{INK}" '
                       f'text-anchor="middle">{fmt.format(v)}</text>')
        out.append(f'<text x="{left + gi * g_w + g_w / 2:.1f}" y="{H - 14}" font-size="12.5" fill="{INK}" '
                   f'text-anchor="middle">{label}</text>')
    out.append(f'<line x1="{left}" x2="{W - right}" y1="{y(0):.1f}" y2="{y(0):.1f}" stroke="{INK2}" '
               f'stroke-width="1"/>')
    out.append("</svg>")
    return "\n".join(out)


# ------------------------------------------------------------------ report

def report(args, results, when):
    cfgs = [(s, m, i, il) for s, m in STRATEGIES for i, il in ISOLATIONS]
    S = {(s, i): results[f"{s}|{i}"]["summary"] for s, _, i, _ in cfgs}
    lines = [
        "# Benchmark: concurrency strategies and isolation levels", "",
        f"Run {when} with `python lab/benchmark.py --runs {args.runs} --bidders {args.bidders} "
        f"--auctions {args.auctions} --rounds {args.rounds}`.", "",
        f"Load for every configuration: {args.bidders} bidders, {args.rounds} rounds each, on {args.auctions} "
        f"fresh auctions; in every round all bidders fire at the same instant (barrier). "
        f"{args.warmup} warm-up run per configuration (discarded), then {args.runs} measured runs, interleaved. "
        f"Retries: up to {args.retries} per bid. Numbers are means over the measured runs "
        "(± standard deviation where shown).", "",
        "| Strategy | Isolation | Violations | Throughput (bids/s) | p50 ms | p95 ms | Retries / 1000 | "
        "Aborts / 1000 | Gave up | Lock wait ms |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for s, _, i, _ in cfgs:
        x = S[(s, i)]
        name = s + (" (= Serializable with retry)" if s == "naive" and i == "Serializable" else "")
        lines.append(f"| {name} | {i} | {x['violations']:.1f} | {x['throughput']:.0f} ± {x['throughput_sd']:.0f} | "
                     f"{x['p50']:.0f} | {x['p95']:.0f} ± {x['p95_sd']:.0f} | {x['retries_per_1000']:.0f} | "
                     f"{x['aborts_per_1000']:.0f} | {x['gave_up']:.1f} | {x['lock_wait_ms']:.0f} |")
    lines += ["",
              "Violations = rows from `auction_pkg.check_invariants()` on the run's auctions and bidders. "
              "Retries count deadlocks, serialization failures and optimistic version conflicts. "
              "Aborts are the transactions PostgreSQL rolled back (deadlock or serialization failure). "
              "Lock wait = sessions waiting for a lock, sampled every 10 ms.", "",
              "![Throughput](benchmark_throughput.svg)", "",
              "![p95 latency](benchmark_p95.svg)", "",
              "![Retries](benchmark_retries.svg)", "",
              "## What the numbers show", ""]
    lines += observations(S)
    return "\n".join(lines) + "\n"


def observations(S):
    o = []
    n_rc = S[("naive", "Read Committed")]
    o.append(f"- **naive at Read Committed** is the only configuration with violations "
             f"({n_rc['violations']:.0f} per run on average): lost updates, because nothing stops two bidders "
             "from acting on the same old price."
             if n_rc["violations"] > 0 else
             "- naive at Read Committed showed no violations in these runs: with no artificial delay the race "
             "window is tiny. The bidding-war lab with `--delay 0.05` shows them every time.")
    rr, ser = S[("naive", "Repeatable Read")], S[("naive", "Serializable")]
    o.append(f"- **The same naive code at Repeatable Read / Serializable**: {rr['violations']:.0f} / "
             f"{ser['violations']:.0f} violations, {rr['aborts_per_1000']:.0f} / {ser['aborts_per_1000']:.0f} "
             "aborts per 1,000 bids. PostgreSQL refuses to let a transaction overwrite a row that changed after "
             "its snapshot was taken: it fails with a serialization error and the harness retries it. That is "
             "\"Serializable with retry\": correct without a single lock in the code, paid for in aborts. In this "
             "load every conflict is two writes to the same row, which Repeatable Read already catches; "
             "Serializable also catches read/write conflicts (write skew across different rows).")
    safe = [(k, v) for k, v in S.items() if v["violations"] == 0]
    (bs, bi), bv = max(safe, key=lambda kv: kv[1]["throughput"])
    o.append(f"- Highest throughput with 0 violations: **{bs} at {bi}**, {bv['throughput']:.0f} bids/s.")
    p, opt = S[("pessimistic", "Read Committed")], S[("optimistic", "Read Committed")]
    o.append(f"- **pessimistic vs optimistic at Read Committed**: p95 {p['p95']:.0f} ms vs {opt['p95']:.0f} ms; "
             f"lock wait {p['lock_wait_ms']:.0f} ms vs {opt['lock_wait_ms']:.0f} ms; retries per 1,000 "
             f"{p['retries_per_1000']:.0f} vs {opt['retries_per_1000']:.0f}. Pessimistic bidders queue for the row "
             "lock; optimistic bidders do not queue while reading but redo the work after a conflict. With all "
             "bidders on a few hot auctions most bids conflict, so the retries cost more than the waiting "
             "saves. Optimistic control pays off when conflicts are rare (many auctions, few bidders each).")
    o.append("- Stricter isolation adds aborts and retries even for the locking strategies, because PostgreSQL "
             "cannot know that the row lock already made the transactions safe.")
    return o


def main():
    args = parse_args()
    cfgs = [(s, m, i, il) for s, m in STRATEGIES for i, il in ISOLATIONS]
    params = dict(dsn=args.dsn, scenario="crowd", bidders=args.bidders, auctions=args.auctions,
                  rounds=args.rounds, retries=args.retries, delay=0.0)
    results = {f"{s}|{i}": {"strategy": s, "isolation": i, "runs": []} for s, _, i, _ in cfgs}
    t0 = time.time()
    try:
        for s, m, i, il in cfgs:
            for _ in range(args.warmup):
                run_war(mode=m, isolation=il, **params)
        for k in range(args.runs):
            for s, m, i, il in cfgs:
                r = run_war(mode=m, isolation=il, seed=1000 + k, **params)
                results[f"{s}|{i}"]["runs"].append(r)
                print(f"run {k + 1}/{args.runs} {s:<11} {i:<15} {r['throughput_per_s']:>6} bids/s  "
                      f"p95 {r['latency_ms']['p95']:>7} ms  retries/1000 {r['retries_per_1000']:>6}  "
                      f"violations {sum(r['violations'].values())}", flush=True)
    except LabError as exc:
        sys.exit(f"benchmark stopped: {exc}")
    for v in results.values():
        v["summary"] = summarize(v["runs"])
        for r in v["runs"]:                       # keep the JSON small
            r.pop("finals", None)
            r.pop("auction_ids", None)

    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    args.out.mkdir(parents=True, exist_ok=True)
    grid = lambda key: [[results[f"{s}|{i}"]["summary"][key] for i, _ in ISOLATIONS] for s, _ in STRATEGIES]  # noqa: E731
    (args.out / "benchmark_throughput.svg").write_text(
        bar_chart("Throughput", "bid attempts per second, higher is better", grid("throughput")))
    (args.out / "benchmark_p95.svg").write_text(
        bar_chart("p95 latency", "milliseconds per bid including retries, lower is better", grid("p95")))
    (args.out / "benchmark_retries.svg").write_text(
        bar_chart("Retries per 1,000 bids", "deadlocks, serialization failures and version conflicts",
                  grid("retries_per_1000")))
    (args.out / "benchmark.json").write_text(json.dumps(
        {"when": when, "params": {k: v for k, v in vars(args).items() if k != "out"}, "results": results},
        indent=1, default=str))
    (args.out / "benchmark_report.md").write_text(report(args, results, when))
    print(f"\ndone in {time.time() - t0:.0f} s: {args.out / 'benchmark_report.md'}")


if __name__ == "__main__":
    main()
