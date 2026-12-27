"""Weekly analysis of the run logs: what broke, how often, and what to fix.

Reads run logs (lib.runlog JSON lines) for a window — local output/runs, plus
the runlog.jsonl attachments of cloud emails saved into a folder — and checks
them against the routines that were expected to run. Each issue gets a
severity, evidence, a proposed fix and whether the fix needs the user's
approval (critical: it touches orders, risk settings, safety invariants or
trading rules).

  python -m lib.runreview --since 2026-12-21 [--until 2026-12-26] [--dir DIR ...] [--md out.md]
"""
import argparse
import collections
import datetime as dt
import glob
import json
import os
import sys

from lib import runlog

SEVERITY = ("critical", "major", "minor")
# routines that are scheduled in the cloud, so a missing run is a real gap
CLOUD_EXPECTED = {"premarket-research": "weekday", "market-open": "weekday",
                  "suggestion-review": "saturday"}
LONG_RUN_MIN = 25


def load_runs(dirs, since, until, skip_open=True):
    """Run logs in [since, until]. The run that is open right now (usually the
    review itself) is skipped: it hasn't ended yet, so it isn't 'never finished'."""
    runs = []
    seen = set()
    open_path = runlog.current_path() if skip_open else None
    for d in dirs:
        for p in sorted(glob.glob(os.path.join(d, "**", "*.jsonl"), recursive=True)):
            if open_path and os.path.abspath(p) == os.path.abspath(open_path):
                continue
            recs = runlog.read(p)
            if not recs or recs[0].get("kind") != "start":
                continue
            day = recs[0]["ts"][:10]
            if not (since <= day <= until) or recs[0]["run_id"] in seen:
                continue
            seen.add(recs[0]["run_id"])
            runs.append({"path": p, "recs": recs, "day": day, "routine": recs[0]["routine"],
                         "mode": recs[0].get("mode"), "run_id": recs[0]["run_id"]})
    return runs


def _issue(sev, title, evidence, fix, needs_approval=False, runs=()):
    return {"severity": sev, "title": title, "evidence": evidence, "fix": fix,
            "needs_approval": needs_approval or sev == "critical", "runs": list(runs)}


def _trading_days(since, until):
    from lib import hours
    d, out = dt.date.fromisoformat(since), []
    while d <= dt.date.fromisoformat(until):
        out.append((d, hours.rth_window(d) is not None))
        d += dt.timedelta(days=1)
    return out


def analyze(runs, since, until, expect_cloud=True):
    issues = []
    by = collections.defaultdict(list)
    for r in runs:
        by[(r["day"], r["routine"])].append(r)

    for r in runs:
        recs, rid = r["recs"], r["run_id"]
        end = next((x for x in reversed(recs) if x["kind"] == "end"), None)
        steps = [x for x in recs if x["kind"] in ("step", "event")]
        orders = [x for x in recs if x["name"] in ("order_transmit", "auto_profit_lock")]
        # --- critical: money-safety signals
        if r["routine"] == "adhoc" and orders:
            issues.append(_issue("major", "orders sent outside any routine run",
                                 f"{rid}: {[o['detail'] for o in orders][:5]}",
                                 "Confirm each was approved in chat; prefer running orders through a "
                                 "routine (or log an 'approval' step with `python -m lib.runlog step`).",
                                 runs=[rid]))
            orders = []
        if r["mode"] in ("no-broker", "cloud") and orders:
            issues.append(_issue("critical", f"{r['routine']}: order activity in a no-broker run",
                                 f"{rid}: {[o['detail'] for o in orders]}",
                                 "Find how an order path ran without a broker; add a guard in lib.ibkr "
                                 "and a test in tests/test_safety.py.", runs=[rid]))
        for i, x in enumerate(recs):
            if x["name"] == "order_transmit" and r["routine"] != "adhoc":
                approved = any(y["kind"] == "step" and "approv" in y["name"].lower() and y["status"] == "ok"
                               for y in recs[:i])
                if not approved:
                    issues.append(_issue("critical", f"{r['routine']}: order sent with no approval step logged",
                                         f"{rid} {x['ts'][11:19]}: {x['detail']}",
                                         "Confirm the user approved it. Skills must log an 'approval' step "
                                         "(who/what was approved) before lib.ibkr.transmit.", runs=[rid]))
            if x["name"] == "auto_profit_lock" and x.get("avg_cost") is not None \
                    and x.get("stop") is not None and float(x["stop"]) < float(x["avg_cost"]):
                issues.append(_issue("critical", "automatic profit-lock below cost",
                                     f"{rid}: {x['detail']}",
                                     "ratchet_lock_oca should have refused; check the caller passed avg_cost.",
                                     runs=[rid]))
        # --- major: broken runs
        if end is None and r["routine"] != "adhoc":
            issues.append(_issue("major", f"{r['routine']}: run never finished",
                                 f"{rid}: last entry {recs[-1]['ts'][11:19]} '{recs[-1]['name']}'",
                                 "Look at the run's transcript for the crash/timeout; make the failing step "
                                 "degrade instead of aborting.", runs=[rid]))
        elif end is not None and end["status"] == "error":
            issues.append(_issue("major", f"{r['routine']}: run ended in error",
                                 f"{rid}: {end.get('detail')}", "Fix the failing step (see the step errors).",
                                 runs=[rid]))
        for x in steps:
            if x["kind"] == "step" and x["status"] == "error":
                issues.append(_issue("major", f"{r['routine']}: step failed — {x['name']}",
                                     f"{rid}: {x.get('detail')}", "Fix or make this step degrade gracefully.",
                                     runs=[rid]))
        if end is not None:
            mins = (dt.datetime.fromisoformat(end["ts"]) - dt.datetime.fromisoformat(recs[0]["ts"])).total_seconds() / 60
            if mins > LONG_RUN_MIN:
                issues.append(_issue("minor", f"{r['routine']}: slow run ({mins:.0f} min)", rid,
                                     "Profile the slow step; cache bars or cut the universe size.", runs=[rid]))

    # --- data problems, grouped across runs
    probs = collections.defaultdict(list)
    for r in runs:
        for x in r["recs"]:
            if x["name"] == "data_problem":
                key = str(x.get("detail", "")).split(":")[0]
                probs[key].append(r["run_id"])
    for key, rids in probs.items():
        rids = sorted(set(rids))
        sev = "major" if len(rids) >= 3 else "minor"
        issues.append(_issue(sev, f"data problem: {key} ({len(rids)} run(s))", ", ".join(rids[:6]),
                             "Check lib.yahoo / lib.health for this source; add a fallback or retry.",
                             runs=rids))

    # --- missing scheduled runs (only since cloud runs started attaching run logs)
    if expect_cloud:
        from lib.config import load_strategy
        logs_since = str(((load_strategy() or {}).get("cloud") or {}).get("runlogs_since") or since)
        for d, trading in _trading_days(max(since, logs_since), until):
            for routine, when in CLOUD_EXPECTED.items():
                due = (when == "weekday" and trading) or (when == "saturday" and d.weekday() == 5)
                if due and not by.get((d.isoformat(), routine)) and d <= dt.date.today():
                    issues.append(_issue("major", f"missing run: {routine} on {d:%a %b %d}",
                                         "no run log (and no email attachment) for that day",
                                         "Check the cloud task's run list (RemoteTrigger list_runs / "
                                         "get_run_log) for that day; fix the prompt or the window gate."))
    order = {s: i for i, s in enumerate(SEVERITY)}
    issues.sort(key=lambda i: (order[i["severity"]], i["title"]))
    return issues


def summary(runs):
    c = collections.Counter((r["routine"], (next((x for x in reversed(r["recs"]) if x["kind"] == "end"), {})
                                            .get("status", "not ended"))) for r in runs)
    return [{"routine": k[0], "status": k[1], "runs": v} for k, v in sorted(c.items())]


def to_markdown(runs, issues):
    lines = [f"**Run logs: {len(runs)} run(s) · {sum(i['severity'] == 'critical' for i in issues)} critical · "
             f"{sum(i['severity'] == 'major' for i in issues)} major · "
             f"{sum(i['severity'] == 'minor' for i in issues)} minor issue(s)**", "",
             "| Routine | Ended | Runs |", "|---|---|---|"]
    lines += [f"| {s['routine']} | {s['status']} | {s['runs']} |" for s in summary(runs)]
    if issues:
        lines += ["", "| Severity | Issue | Evidence | Proposed fix | Needs approval |", "|---|---|---|---|---|"]
        lines += [f"| {i['severity']} | {i['title']} | {str(i['evidence'])[:140]} | {i['fix']} | "
                  f"{'yes' if i['needs_approval'] else 'no'} |" for i in issues]
    else:
        lines += ["", "No issues found."]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", required=True); ap.add_argument("--until")
    ap.add_argument("--dir", action="append", default=[])
    ap.add_argument("--no-expect-cloud", action="store_true")
    ap.add_argument("--md"); ap.add_argument("--json")
    a = ap.parse_args(argv)
    until = a.until or dt.date.today().isoformat()
    dirs = a.dir or [runlog._runs_dir()]
    runs = load_runs(dirs, a.since, until)
    issues = analyze(runs, a.since, until, expect_cloud=not a.no_expect_cloud)
    md = to_markdown(runs, issues)
    print(md)
    if a.md:
        open(a.md, "w", encoding="utf-8").write(md + "\n")
    if a.json:
        json.dump({"runs": summary(runs), "issues": issues}, open(a.json, "w"), indent=1)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with runlog.script("runreview", sys.argv[1:]):
        main()
