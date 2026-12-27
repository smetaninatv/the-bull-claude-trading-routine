"""Token usage, cost and time of a run, measured from Claude Code transcripts.

Claude Code writes every model call to a session transcript
(~/.claude/projects/<project slug>/<session>.jsonl, subagents in
<session>/subagents/*.jsonl) with the API's `usage` block: input, 5-min and
1-hour cache writes, cache reads, output, web searches, and a timestamp. A
run's usage is the calls whose timestamps fall between its run-log start and
end — exact for a cloud run (one session) and for a skill run inside a long
local session alike.

Counting rules:
  - one model call = one message id (the transcript repeats a message once per
    content block; counting records would double-count — 1066 records vs 452
    calls in one session);
  - cost = each token class at its own rate from config/usage.yaml (API rates;
    with a Claude subscription this is the API-EQUIVALENT cost, not a bill);
  - `cache_read_share` = cache-read tokens / all input tokens (uncached +
    cache writes + cache reads). Note: some tools define "cache hit rate" as
    reads / writes instead; this is the share of input served from cache.

  python -m lib.usage run [RUNLOG.jsonl]     # usage of the current/last run
  python -m lib.usage window START END       # ISO times, ET if naive
"""
import argparse
import datetime as dt
import glob
import json
import os
import sys

import yaml

from lib import clock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN_KEYS = ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output")


def prices(path=None):
    path = path or os.path.join(_ROOT, "config", "usage.yaml")
    try:
        return yaml.safe_load(open(path, encoding="utf-8")) or {}
    except Exception:
        return {}


def transcripts_dir():
    """This project's transcript folder (TRADING_TRANSCRIPTS_DIR overrides)."""
    env = os.environ.get("TRADING_TRANSCRIPTS_DIR")
    if env:
        return env
    slug = os.path.abspath(_ROOT).replace(os.sep, "-")
    return os.path.join(os.path.expanduser("~"), ".claude", "projects", slug)


def transcript_files(since=None, base=None):
    """Main and subagent transcripts, optionally only those modified since `since`."""
    base = base or transcripts_dir()
    files = glob.glob(os.path.join(base, "*.jsonl")) + \
        glob.glob(os.path.join(base, "*", "subagents", "*.jsonl"))
    if since is not None:
        cutoff = since.timestamp() - 60
        files = [f for f in files if os.path.getmtime(f) >= cutoff]
    return sorted(files)


def _parse_ts(s):
    t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return t if t.tzinfo else clock.ET.localize(t)


def calls(files, start=None, end=None):
    """One dict per model call (deduped by message id) inside [start, end]."""
    seen = {}
    for f in files:
        sub = os.sep + "subagents" + os.sep in f
        try:
            fh = open(f, encoding="utf-8")
        except OSError:
            continue
        for line in fh:
            if '"usage"' not in line:
                continue
            try:
                r = json.loads(line)
            except ValueError:
                continue
            m = r.get("message")
            if r.get("type") != "assistant" or not isinstance(m, dict) or not m.get("usage") \
                    or m.get("model") == "<synthetic>":      # Claude Code placeholder, no tokens
                continue
            try:
                ts = _parse_ts(r["timestamp"])
            except Exception:
                continue
            if (start and ts < start) or (end and ts > end):
                continue
            u = m["usage"]
            cc = u.get("cache_creation") or {}
            w1h = int(cc.get("ephemeral_1h_input_tokens") or 0)
            w5m = int(cc.get("ephemeral_5m_input_tokens") or 0)
            if not cc:                                   # older transcripts: no split
                w5m = int(u.get("cache_creation_input_tokens") or 0)
            stu = u.get("server_tool_use") or {}
            rec = {"id": m.get("id") or r.get("requestId") or line[:64], "ts": ts,
                   "model": m.get("model") or "unknown", "subagent": sub or bool(r.get("isSidechain")),
                   "input": int(u.get("input_tokens") or 0), "cache_write_5m": w5m, "cache_write_1h": w1h,
                   "cache_read": int(u.get("cache_read_input_tokens") or 0),
                   "output": int(u.get("output_tokens") or 0),
                   "web_search": int(stu.get("web_search_requests") or 0),
                   "web_fetch": int(stu.get("web_fetch_requests") or 0)}
            prev = seen.get(rec["id"])
            if prev is None or rec["output"] >= prev["output"]:   # keep the final usage of a call
                seen[rec["id"]] = rec
        fh.close()
    return sorted(seen.values(), key=lambda c: c["ts"])


def cost_of(call, table=None):
    """USD for one call, or None when the model has no price."""
    table = table if table is not None else prices()
    p = (table.get("models") or {}).get(call["model"])
    if not p:
        return None
    usd = sum(call[k] * float(p[k]) for k in TOKEN_KEYS) / 1e6
    usd += call.get("web_search", 0) * float(table.get("web_search_per_1000", 10)) / 1000
    usd += call.get("web_fetch", 0) * float(table.get("web_fetch_per_1000", 0)) / 1000
    return usd


def summarize(cs, table=None):
    """Totals per model and overall for a list of calls."""
    table = table if table is not None else prices()
    by = {}
    unpriced = set()
    for c in cs:
        m = by.setdefault(c["model"], {k: 0 for k in TOKEN_KEYS + ("web_search", "calls")} | {"cost_usd": 0.0})
        for k in TOKEN_KEYS + ("web_search",):
            m[k] += c[k]
        m["calls"] += 1
        usd = cost_of(c, table)
        if usd is None:
            unpriced.add(c["model"])
        else:
            m["cost_usd"] += usd
    tot = {k: sum(m[k] for m in by.values()) for k in TOKEN_KEYS + ("web_search", "calls")}
    tot["cost_usd"] = round(sum(m["cost_usd"] for m in by.values()), 4)
    all_in = tot["input"] + tot["cache_write_5m"] + tot["cache_write_1h"] + tot["cache_read"]
    tot["cache_read_share"] = round(tot["cache_read"] / all_in, 4) if all_in else None
    tot["subagent_calls"] = sum(1 for c in cs if c["subagent"])
    for m in by.values():
        m["cost_usd"] = round(m["cost_usd"], 4)
    return {"total": tot, "by_model": by, "unpriced_models": sorted(unpriced)}


def for_window(start, end=None, base=None):
    end = end or clock.now_et()
    return summarize(calls(transcript_files(since=start, base=base), start, end))


def for_run(path):
    """Usage between a run log's start record and its end (or now)."""
    from lib import runlog
    recs = runlog.read(path)
    if not recs:
        return None
    start = _parse_ts(recs[0]["ts"])
    endrec = next((r for r in reversed(recs) if r.get("kind") == "end"), None)
    end = _parse_ts(endrec["ts"]) if endrec else clock.now_et()
    s = for_window(start, end)
    s["duration_s"] = round((end - start).total_seconds(), 1)
    return s


def main(argv=None):
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run"); p.add_argument("path", nargs="?")
    p = sub.add_parser("window"); p.add_argument("start"); p.add_argument("end", nargs="?")
    a = ap.parse_args(argv)
    if a.cmd == "run":
        from lib import runlog
        path = a.path or runlog.current_path() or runlog.last_path()
        print(json.dumps(for_run(path) if path else None, indent=1, default=str))
    else:
        s = for_window(_parse_ts(a.start), _parse_ts(a.end) if a.end else None)
        print(json.dumps(s, indent=1, default=str))


if __name__ == "__main__":
    sys.path.insert(0, _ROOT)
    main()
