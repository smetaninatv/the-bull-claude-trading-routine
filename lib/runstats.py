"""Weekly time / token / cost statistics per routine, from the run logs.

Statistics practices applied (see docs/TESTING.md § Run statistics):
  - durations and costs are right-skewed, so the headline is the MEDIAN with
    p90 (p95 only when n >= 20); the mean is shown for cost because totals and
    means add up exactly to what was spent;
  - percentiles are computed from the raw per-run values, never averaged
    across groups or weeks;
  - n is always shown; below 5 runs no percentile beyond the median is given
    (min/max instead) and comparisons are marked "too few runs";
  - outliers use the robust modified z-score (Iglewicz & Hoaglin):
    0.6745 × (x − median) / MAD > 3.5, not mean ± SD (one long run inflates SD);
  - cost is judged per completed run (status ok), not per call;
  - week-over-week change compares medians and is only stated when both weeks
    have n >= 3;
  - cache_read_share = cache-read tokens / all input tokens.

  python -m lib.runstats --since 2026-12-21 [--until ...] [--prev-since 2026-12-14] [--dir DIR ...] [--evals results.json] [--md out.md]
"""
import argparse
import collections
import datetime as dt
import json
import math
import os
import statistics
import sys

from lib import runlog

MIN_N_PCTL = 5
MIN_N_P95 = 20
MIN_N_WOW = 3
MAD_Z = 3.5


def pctl(xs, q):
    """Percentile by linear interpolation between closest ranks (q in 0..100)."""
    xs = sorted(xs)
    if not xs:
        return None
    if len(xs) == 1:
        return xs[0]
    k = (len(xs) - 1) * q / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def mad_outliers(values, ids):
    """(id, value, modified z) for values with modified z-score > MAD_Z."""
    if len(values) < MIN_N_PCTL:
        return []
    med = statistics.median(values)
    mad = statistics.median(abs(v - med) for v in values)
    if mad == 0:
        return []
    out = []
    for i, v in zip(ids, values):
        z = 0.6745 * (v - med) / mad
        if z > MAD_Z:
            out.append((i, v, round(z, 1)))
    return out


def runs_from_logs(dirs, since, until):
    """One record per finished run: routine, mode, status, duration, cost, tokens, steps."""
    from lib.runreview import load_runs
    out = []
    for r in load_runs(dirs, since, until):
        if r["routine"] == "adhoc":
            continue
        end = next((x for x in reversed(r["recs"]) if x["kind"] == "end"), None)
        steps, prev = [], dt.datetime.fromisoformat(r["recs"][0]["ts"])
        for x in r["recs"][1:]:
            t = dt.datetime.fromisoformat(x["ts"])
            if x["kind"] == "step":
                steps.append((x["name"], (t - prev).total_seconds()))
                prev = t
        out.append({"run_id": r["run_id"], "routine": r["routine"], "mode": r["mode"], "day": r["day"],
                    "status": end["status"] if end else "not ended",
                    "duration_s": (end or {}).get("duration_s"), "cost_usd": (end or {}).get("cost_usd"),
                    "tokens": (end or {}).get("tokens") or {}, "calls": (end or {}).get("calls"),
                    "cache_read_share": (end or {}).get("cache_read_share"),
                    "by_model": (end or {}).get("by_model") or {}, "steps": steps})
    return out


def runs_from_evals(path):
    """Agent-eval scenarios (evals/agent results.json) as runs of 'agent-eval:<name>'."""
    try:
        res = json.load(open(path, encoding="utf-8"))
    except Exception:
        return []
    out = []
    for r in res:
        u = r.get("usage") or {}
        out.append({"run_id": f"eval-{r['name']}", "routine": f"agent-eval:{r['name']}", "mode": "eval",
                    "day": r.get("day", ""), "status": "ok" if r.get("passed") else "error",
                    "duration_s": r.get("seconds"), "cost_usd": r.get("cost_usd"),
                    "tokens": u, "calls": r.get("num_turns"), "cache_read_share": None,
                    "by_model": {}, "steps": []})
    return out


def group_stats(runs):
    """Per routine: n, ok, duration and cost distributions, tokens, outliers, slowest steps."""
    by = collections.defaultdict(list)
    for r in runs:
        by[r["routine"]].append(r)
    stats = {}
    for routine, rs in sorted(by.items()):
        n = len(rs)
        ok = [r for r in rs if r["status"] == "ok"]
        d = [r["duration_s"] for r in rs if r["duration_s"] is not None]
        c = [r["cost_usd"] for r in rs if r["cost_usd"] is not None]
        c_ok = [r["cost_usd"] for r in ok if r["cost_usd"] is not None]
        tok = collections.Counter()
        for r in rs:
            tok.update({k: v for k, v in (r["tokens"] or {}).items() if isinstance(v, (int, float))})
        shares = [r["cache_read_share"] for r in rs if r["cache_read_share"] is not None]
        step_t = collections.defaultdict(list)
        for r in rs:
            for name, secs in r["steps"]:
                step_t[name].append(secs)
        slow = sorted(((statistics.median(v), k, len(v)) for k, v in step_t.items()), reverse=True)[:3]
        models = collections.Counter()
        for r in rs:
            for m, v in (r["by_model"] or {}).items():
                models[m] += v.get("cost_usd") or 0
        stats[routine] = {
            "n": n, "ok": len(ok), "success_rate": round(len(ok) / n, 3) if n else None,
            "duration_s": _dist(d), "cost_usd": _dist(c, with_mean=True),
            "cost_per_ok_run": round(sum(c_ok) / len(c_ok), 4) if c_ok else None,
            "tokens_total": dict(tok), "tokens_median_per_run": _median_tokens(rs),
            "cache_read_share_median": round(statistics.median(shares), 3) if shares else None,
            "cost_by_model": {m: round(v, 4) for m, v in models.most_common()},
            "outliers": {"duration": mad_outliers(d, [r["run_id"] for r in rs if r["duration_s"] is not None]),
                         "cost": mad_outliers(c, [r["run_id"] for r in rs if r["cost_usd"] is not None])},
            "slowest_steps": [{"step": k, "median_s": round(m, 1), "n": k_n} for m, k, k_n in slow],
        }
    return stats


def _median_tokens(rs):
    keys = set().union(*[set((r["tokens"] or {}).keys()) for r in rs]) if rs else set()
    out = {}
    for k in sorted(keys):
        vals = [r["tokens"][k] for r in rs if isinstance((r["tokens"] or {}).get(k), (int, float))]
        if vals:
            out[k] = int(statistics.median(vals))
    return out


def _dist(xs, with_mean=False):
    if not xs:
        return {"n": 0}
    d = {"n": len(xs), "total": round(sum(xs), 4), "median": round(statistics.median(xs), 4),
         "min": round(min(xs), 4), "max": round(max(xs), 4)}
    if len(xs) >= MIN_N_PCTL:
        d["p25"], d["p75"], d["p90"] = (round(pctl(xs, q), 4) for q in (25, 75, 90))
    if len(xs) >= MIN_N_P95:
        d["p95"] = round(pctl(xs, 95), 4)
    if with_mean:
        d["mean"] = round(statistics.fmean(xs), 4)
    return d


def wow(cur, prev):
    """Week-over-week change of the medians, per routine and metric."""
    out = {}
    for routine, s in cur.items():
        p = prev.get(routine)
        row = {}
        for metric in ("duration_s", "cost_usd"):
            a, b = s[metric], (p or {}).get(metric, {"n": 0})
            if a.get("n", 0) >= MIN_N_WOW and b.get("n", 0) >= MIN_N_WOW and b["median"]:
                row[metric] = round((a["median"] - b["median"]) / b["median"] * 100, 1)
            else:
                row[metric] = None
        out[routine] = row
    return out


def _fmt_s(x):
    return "—" if x is None else (f"{x/60:.1f} min" if x >= 90 else f"{x:.0f} s")


def _fmt_usd(x):
    return "—" if x is None else f"${x:.2f}"


def to_markdown(stats, changes=None, since="", until=""):
    lines = [f"**Time & cost per routine, {since} → {until}** (API-equivalent cost; "
             f"median, p90 only when n ≥ {MIN_N_PCTL})", "",
             "| Routine | Runs (ok) | Time median | Time p90 / max | Cost median | Cost p90 / max | Cost total | "
             "Cost / ok run | Tokens/run (in · cache read · out) | Cache read share | Δ median vs last week |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for routine, s in stats.items():
        d, c, t = s["duration_s"], s["cost_usd"], s["tokens_median_per_run"]
        tail_d = _fmt_s(d.get("p90")) if "p90" in d else f"max {_fmt_s(d.get('max'))}"
        tail_c = _fmt_usd(c.get("p90")) if "p90" in c else f"max {_fmt_usd(c.get('max'))}"
        ch = (changes or {}).get(routine) or {}
        chs = " · ".join(f"{'time' if k == 'duration_s' else 'cost'} {v:+.0f}%" for k, v in ch.items() if v is not None) \
            or "too few runs"
        tin = t.get("input", 0) + t.get("cache_write_5m", 0) + t.get("cache_write_1h", 0)
        share = s["cache_read_share_median"]
        share_s = "—" if share is None else f"{share:.0%}"
        lines.append(f"| {routine} | {s['n']} ({s['ok']}) | {_fmt_s(d.get('median'))} | {tail_d} | "
                     f"{_fmt_usd(c.get('median'))} | {tail_c} | {_fmt_usd(c.get('total'))} | "
                     f"{_fmt_usd(s['cost_per_ok_run'])} | {tin:,} · {t.get('cache_read', 0):,} · {t.get('output', 0):,} | "
                     f"{share_s} | {chs} |")
    out = []
    for routine, s in stats.items():
        for kind in ("duration", "cost"):
            for rid, v, z in s["outliers"][kind]:
                out.append(f"- {routine} `{rid}`: {kind} {(_fmt_s(v) if kind == 'duration' else _fmt_usd(v))} "
                           f"(modified z {z})")
    if out:
        lines += ["", "**Outliers** (robust modified z-score > 3.5):", *out]
    slow = [f"- {r}: " + ", ".join(f"{x['step']} {_fmt_s(x['median_s'])}" for x in s["slowest_steps"])
            for r, s in stats.items() if s["slowest_steps"]]
    if slow:
        lines += ["", "**Slowest steps** (median per step):", *slow]
    total = sum((s["cost_usd"].get("total") or 0) for s in stats.values())
    lines += ["", f"Week total: {_fmt_usd(total)} API-equivalent across {sum(s['n'] for s in stats.values())} runs."]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True); ap.add_argument("--until")
    ap.add_argument("--prev-since"); ap.add_argument("--dir", action="append", default=[])
    ap.add_argument("--evals"); ap.add_argument("--md"); ap.add_argument("--json")
    a = ap.parse_args(argv)
    until = a.until or dt.date.today().isoformat()
    dirs = a.dir or [runlog._runs_dir()]
    runs = runs_from_logs(dirs, a.since, until) + (runs_from_evals(a.evals) if a.evals else [])
    stats = group_stats(runs)
    changes = None
    if a.prev_since:
        prev_until = (dt.date.fromisoformat(a.since) - dt.timedelta(days=1)).isoformat()
        changes = wow(stats, group_stats(runs_from_logs(dirs, a.prev_since, prev_until)))
    md = to_markdown(stats, changes, a.since, until)
    print(md)
    if a.md:
        open(a.md, "w", encoding="utf-8").write(md + "\n")
    if a.json:
        json.dump({"stats": stats, "week_over_week": changes}, open(a.json, "w"), indent=1, default=str)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with runlog.script("runstats", sys.argv[1:]):
        main()
