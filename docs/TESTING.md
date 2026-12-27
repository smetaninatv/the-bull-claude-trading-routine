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

## Run statistics (time, tokens, cost)

Each run log's `end` record holds `duration_s`, `calls`, `tokens` (uncached input,
5-min and 1-hour cache writes, cache reads, output), `web_search`, `cache_read_share`,
`cost_usd` and cost per model. They come from Claude Code's session transcripts
(`lib/usage.py`): the model calls whose timestamps fall inside the run, each counted
once by message id. Prices are in `config/usage.yaml`, from Anthropic's pricing page.
With a Claude subscription these are **API-equivalent** costs, not a bill.

`python -m lib.runstats` reports them per routine. The rules it follows:

- **Median and p90, not the mean, for time and cost.** Both are right-skewed: a few
  long runs hide behind a mean. p95 is shown only at n ≥ 20.
  ([Redis](https://redis.io/blog/p95-latency/), [ClickHouse](https://clickhouse.com/resources/engineering/percentiles-vs-averages))
- **Mean and total for spend.** Means add up exactly, so they answer "what did this
  cost" ([Brooker](https://brooker.co.za/blog/2017/12/28/mean.html)).
- **Percentiles from raw runs, never averaged** across routines or weeks.
- **Always show n.** Below 5 runs only the median and min/max are given, and a
  week-over-week change needs at least 3 runs in both weeks.
- **Robust outliers:** modified z-score `0.6745·(x−median)/MAD > 3.5` (Iglewicz & Hoaglin),
  not mean ± SD, which one long run inflates.
- **Full token breakdown** (uncached, cache writes, cache reads, output), so cost can be
  checked and nothing is double-counted
  ([Datadog](https://docs.datadoghq.com/llm_observability/monitoring/cost/),
  [Grafana](https://grafana.com/docs/grafana-cloud/observe-and-act/agent-observability/observe-and-troubleshoot/cost-optimization.md)).
- **`cache_read_share`** = cache reads ÷ all input tokens. Some tools call "cache hit
  rate" reads ÷ writes instead; this one is the share of input served from cache.
- **Cost per completed run** (status ok) is the efficiency number
  ([Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing)).

Agent-eval results also record time, turns, tokens and cost per scenario (from
`claude -p` output), plus the judge's cost.

Not counted: the final turns after a cloud run closes its log (sending the email and
the closing reply, usually a few percent of the run).
