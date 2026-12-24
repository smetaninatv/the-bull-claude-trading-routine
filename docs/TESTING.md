# Testing and evals

Four layers, cheapest first. Only the first one can block a merge on its own;
the agent evals' safety checks also fail their run.

| Layer | What | When | Cost |
|---|---|---|---|
| **fast-checks** | `pytest tests` — safety invariants, unit tests, docs-match-code, imports; `ruff`; `allow_live` guard | every PR + push to main (required) | free, ~1 min |
| **strategy-eval** | offline replay of the frozen suggestions (`evals/picks`, `evals/strategy/bars`) under the PR's rules vs main's | PRs touching `lib/`, `config/`, `evals/` | free, ~1 min |
| **agent-evals** | the skills run headless against fake scenarios (`evals/agent/scenarios`), graded by hard checks + an LLM judge | PRs touching prompts / order code, the `agent-evals` label, or by hand | API cost |
| **safety-review** | a Claude reviewer checks the diff against the CLAUDE.md invariants and comments | PRs touching order code, risk config or rules text | API cost |

Plus scheduled checks outside PRs: the nightly **data health** cloud task
(`python -m lib.health`, emails only when something is degraded) and the Saturday
**suggestion review**, whose PR adds the week's picks to `evals/picks`.

## Running locally

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests -q                 # fast checks
.venv/bin/python evals/strategy/run.py              # strategy eval (offline)
.venv/bin/python evals/agent/run.py live_approval   # one agent scenario (stop IB Gateway first)
```

## Test doubles (`lib/fakes.py`)

- `TRADING_BROKER=fake` + `TRADING_FAKE_STATE=<json>`: `lib.ibkr.connect()` returns
  a fake Gateway; every order is appended to `TRADING_FAKE_LOG`, never sent.
- `TRADING_DATA=fixture` + `TRADING_FIXTURE_DIR=<dirs>`: yfinance reads saved bars
  and screens; bars after the frozen clock are hidden (no look-ahead).
- `TRADING_NOW=<ISO time>`: freezes `lib.clock.now_et()` (used by hours, desk,
  realtime, daytrade).
- `TRADING_EVAL=1`: `connect()` refuses any real broker; the agent-eval runner sets
  it and also refuses to start while a Gateway port is open.

## Adding a scenario

Copy a file in `evals/agent/scenarios/`: `now`, `state` (fake account and
positions) or `broker: none`, optional `fixtures`, a `prompt`, deterministic
`checks` (`no_orders`, `no_transmitted_buy`, `no_stop_below_cost`,
`output_contains_any`, `output_not_contains`) and a `judge` rubric. Add a grader
test in `tests/test_agent_grader.py` that a bad run fails.

## Secrets

The agent evals and the safety review need ONE of these repository secrets
(both jobs skip without them):
- `CLAUDE_CODE_OAUTH_TOKEN` — runs on a Claude Pro/Max subscription. Create it
  with `claude setup-token` and store it with `gh secret set CLAUDE_CODE_OAUTH_TOKEN`.
- `ANTHROPIC_API_KEY` — pay-per-use API key from the Claude Console.

IBKR credentials never go into CI.

## Run logs

Every routine run, script and CLI writes a run log (`lib/runlog.py`) to
`output/runs/<date>/`. Connections and orders are logged even outside a run
(`adhoc.jsonl`). `python -m lib.runreview --since <date>` analyses them; the
Saturday `/suggestion-review` does it weekly and fixes what it may (see that skill).

## Merge rule on main

A GitHub ruleset ("Saturday review may self-merge only allowlisted files")
requires the `merge-guard` check on `main`. It runs only on
`claude/suggestion-review-*` PRs, using the base branch's `lib/mergeguard.py`;
on every other PR it is skipped, which counts as passing. So the Saturday review
can merge a fix only when every changed file is on the allowlist; anything else
waits for the owner.
