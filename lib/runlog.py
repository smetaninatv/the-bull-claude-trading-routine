"""Run log: every routine run records its steps and results (JSON lines).

One file per run: output/runs/<ET date>/<routine>-<HHMMSS>.jsonl. A run is
opened with `start()`; the path is remembered in output/runs/current.json so
the separate Python calls a skill makes all append to the same run. Events:

  {"ts", "run_id", "routine", "kind": "start"|"step"|"event"|"end",
   "name", "status": "ok"|"warn"|"error"|"skip", "detail", ...}

The code logs some events by itself (so they never depend on the agent
remembering): broker connections (paper/live), every order transmitted, the
automatic profit-lock and data-source problems (lib.yahoo). Connections and
orders are logged even with no run open — into output/runs/<date>/adhoc.jsonl —
so an order from a one-off script is never unrecorded. Every CLI/script wraps
itself in `runlog.script(...)`: its own run, or a step of the open routine run. Skills log their numbered steps through the CLI:

  python -m lib.runlog start market-open --mode cloud
  python -m lib.runlog step "1b holdings review" ok "7 positions, 0 stops placed"
  python -m lib.runlog end ok "0 buy now, 2 wait"
  python -m lib.runlog show            # the current (or last) run, as markdown
  python -m lib.runlog path            # its file (cloud runs attach it to the email)

Logging never raises: a broken log must not break a trading routine.
"""
import argparse
import datetime
import glob
import json
import os
import sys

from lib import clock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNS_DIR = os.path.join(_ROOT, "output", "runs")
CURRENT = os.path.join(RUNS_DIR, "current.json")
STATUSES = ("ok", "warn", "error", "skip")


def _now():
    return clock.now_et()


def _runs_dir():
    return os.environ.get("TRADING_RUNS_DIR") or RUNS_DIR


def _current_file():
    return os.path.join(_runs_dir(), "current.json")


def current_path():
    """Path of the open run's log, or None."""
    try:
        with open(_current_file(), encoding="utf-8") as f:
            cur = json.load(f)
        return cur["path"] if not cur.get("ended") else None
    except Exception:
        return None


def last_path():
    """The most recent run log (open or ended), or None."""
    try:
        with open(_current_file(), encoding="utf-8") as f:
            return json.load(f)["path"]
    except Exception:
        files = sorted(glob.glob(os.path.join(_runs_dir(), "*", "*.jsonl")))
        return files[-1] if files else None


def _write(path, rec):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    except Exception:
        pass


def _meta():
    try:
        with open(_current_file(), encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def start(routine, mode=None, note=None):
    """Open a run log for `routine` and make it current. Returns its path."""
    try:
        now = _now()
        if mode is None:
            try:
                from lib.ibkr import broker_available
                mode = "local" if broker_available() else "no-broker"
            except Exception:
                mode = "unknown"
        run_id = f"{routine}-{now:%Y%m%d-%H%M%S}"
        path = os.path.join(_runs_dir(), f"{now:%Y-%m-%d}", f"{routine}-{now:%H%M%S}.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(_current_file(), "w", encoding="utf-8") as f:
            json.dump({"path": path, "run_id": run_id, "routine": routine, "started": now.isoformat()}, f)
        _write(path, {"ts": now.isoformat(), "run_id": run_id, "routine": routine, "kind": "start",
                      "name": "start", "status": "ok", "mode": mode, "detail": note or ""})
        return path
    except Exception:
        return None


def _adhoc_path():
    """Today's catch-all log for safety events that happen with no run open
    (e.g. an order sent from a one-off script). Created with a start record."""
    now = _now()
    path = os.path.join(_runs_dir(), f"{now:%Y-%m-%d}", "adhoc.jsonl")
    if not os.path.exists(path):
        _write(path, {"ts": now.isoformat(), "run_id": f"adhoc-{now:%Y%m%d}", "routine": "adhoc",
                      "kind": "start", "name": "start", "status": "ok", "mode": "adhoc",
                      "detail": "events outside any routine run"})
    return path


def _rec(kind, name, status, detail, always=False, **extra):
    path = current_path()
    if not path and always:
        path = _adhoc_path()
        rec = {"ts": _now().isoformat(), "run_id": f"adhoc-{_now():%Y%m%d}", "routine": "adhoc",
               "kind": kind, "name": name, "status": status if status in STATUSES else "ok",
               "detail": detail}
        rec.update(extra)
        _write(path, rec)
        return rec
    if not path:
        return None
    m = _meta()
    rec = {"ts": _now().isoformat(), "run_id": m.get("run_id"), "routine": m.get("routine"),
           "kind": kind, "name": name, "status": status if status in STATUSES else "ok",
           "detail": detail}
    rec.update(extra)
    _write(path, rec)
    return rec


def step(name, status="ok", detail="", **extra):
    """A numbered skill step and its outcome."""
    return _rec("step", name, status, detail, **extra)


def event(name, status="ok", detail="", always=False, **extra):
    """Something the code did (order, connection, data problem). Without an open
    run it is dropped — unless `always=True` (safety events: connections and
    orders), which go to today's adhoc.jsonl so they are never lost."""
    return _rec("event", name, status, detail, always=always, **extra)


class script:
    """Log a script/CLI run. Inside an open routine run it is one step of that
    run; otherwise it opens (and closes) its own run `script-<name>`.

        with runlog.script("scorecard", args=sys.argv[1:]) as log:
            ...
            log.result = "11 picks, -1.83R"

    An exception is logged as an error (with its message) and re-raised."""

    def __init__(self, name, args=None):
        self.name, self.args, self.result, self.status = name, args, "", "ok"
        self._own = False

    def __enter__(self):
        try:
            self._own = current_path() is None
            if self._own:
                start(f"script-{self.name}", mode="script", note=" ".join(map(str, self.args or [])))
        except Exception:
            pass
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if isinstance(exc, SystemExit):
                if exc.code not in (0, None):
                    self.status = "error"
                    self.result = self.result or f"exit {exc.code}"
            elif exc is not None:
                self.status, self.result = "error", f"{exc_type.__name__}: {exc}"
            if self._own:
                end(self.status, self.result)
            else:
                step(f"script {self.name}", self.status,
                     (" ".join(map(str, self.args or [])) + " → " + str(self.result)).strip(" →"))
        except Exception:
            pass
        return False


def _measure(path):
    """Duration, tokens and API-equivalent cost of the run so far (lib.usage).
    Empty dict when transcripts aren't available (e.g. a plain script run)."""
    try:
        recs = read(path)
        start = datetime.datetime.fromisoformat(recs[0]["ts"])
        out = {"duration_s": round((_now() - start).total_seconds(), 1)}
        from lib import usage
        u = usage.for_window(start, _now())
        if u["total"]["calls"]:
            out.update(cost_usd=u["total"]["cost_usd"], calls=u["total"]["calls"],
                       tokens={k: u["total"][k] for k in usage.TOKEN_KEYS},
                       web_search=u["total"]["web_search"],
                       cache_read_share=u["total"]["cache_read_share"],
                       subagent_calls=u["total"]["subagent_calls"],
                       by_model={m: {"calls": v["calls"], "cost_usd": v["cost_usd"]}
                                 for m, v in u["by_model"].items()},
                       unpriced_models=u["unpriced_models"])
        return out
    except Exception:
        return {}


def end(status="ok", result=""):
    """Close the run with its overall result, its duration and — when Claude
    Code transcripts are available — its tokens and API-equivalent cost."""
    path = current_path()
    if not path:
        return None
    _rec("end", "end", status, result, **_measure(path))
    try:
        m = _meta(); m["ended"] = _now().isoformat()
        with open(_current_file(), "w", encoding="utf-8") as f:
            json.dump(m, f)
    except Exception:
        pass
    return path


def read(path):
    try:
        return [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]
    except Exception:
        return []


def to_markdown(path):
    recs = read(path)
    if not recs:
        return f"(no run log at {path})"
    s = recs[0]; e = next((r for r in reversed(recs) if r["kind"] == "end"), None)
    t0 = datetime.datetime.fromisoformat(s["ts"])
    dur = (datetime.datetime.fromisoformat(e["ts"]) - t0).total_seconds() if e else None
    head = (f"**{s.get('routine')}** run {s.get('run_id')} · mode {s.get('mode')} · "
            f"{'ended ' + e['status'] if e else 'NOT ENDED'}"
            + (f" in {dur/60:.1f} min" if dur is not None else ""))
    lines = [head, "", "| time ET | kind | step / event | status | detail |", "|---|---|---|---|---|"]
    for r in recs:
        t = datetime.datetime.fromisoformat(r["ts"]).strftime("%H:%M:%S")
        lines.append(f"| {t} | {r['kind']} | {r['name']} | {r['status']} | {str(r.get('detail', ''))[:160]} |")
    if e:
        lines += ["", f"Result: {e.get('detail', '')}"]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Run log for the trading desk routines")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("start"); p.add_argument("routine"); p.add_argument("--mode"); p.add_argument("--note")
    p = sub.add_parser("step"); p.add_argument("name"); p.add_argument("status", nargs="?", default="ok")
    p.add_argument("detail", nargs="?", default="")
    p = sub.add_parser("end"); p.add_argument("status", nargs="?", default="ok"); p.add_argument("result", nargs="?", default="")
    sub.add_parser("show"); sub.add_parser("path")
    a = ap.parse_args(argv)
    if a.cmd == "start":
        print(start(a.routine, a.mode, a.note))
    elif a.cmd == "step":
        step(a.name, a.status, a.detail)
    elif a.cmd == "end":
        print(end(a.status, a.result))
    elif a.cmd == "show":
        print(to_markdown(current_path() or last_path() or ""))
    elif a.cmd == "path":
        print(current_path() or last_path() or "")


if __name__ == "__main__":
    sys.path.insert(0, _ROOT)
    main()
