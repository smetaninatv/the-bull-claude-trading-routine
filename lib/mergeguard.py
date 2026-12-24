"""Which PRs the Saturday review may merge on its own.

A fix is "non-critical" ONLY if every file it changes matches SELF_MERGE_ALLOW.
Anything else — order code, stops/indicators, screening, sizing, config, rules
text, skills, CLAUDE.md, CI — needs the user's merge. This is a path check,
not the agent's judgement (safety review on PR #18).

  python -m lib.mergeguard origin/main...HEAD    # exit 0 = may self-merge, 1 = needs approval

CI runs the copy of this file from the BASE branch, so a PR cannot loosen the
allowlist and approve itself.
"""
import fnmatch
import subprocess
import sys

SELF_MERGE_ALLOW = (
    "evals/picks/*.json",
    "evals/strategy/bars/*.csv.gz",
    "tests/test_units.py",
    "tests/test_cleanup.py",
    "tests/test_imports.py",
    "docs/TESTING.md",
    "README.md",
    "lib/cleanup.py",
    "lib/scorecard.py",
    "lib/health.py",
    "lib/yahoo.py",
)
# Never self-merged even if a pattern above were widened: the tests that guard
# the invariants, the guard itself, and anything that changes orders or rules.
NEVER = ("tests/test_safety.py", "tests/test_docs_contract.py", "tests/test_agent_grader.py",
         "tests/conftest.py", "lib/mergeguard.py",
         "lib/runlog.py", "lib/runreview.py")   # they produce the approval evidence


def _allowed(path):
    if path in NEVER:
        return False
    # fnmatch's * crosses "/"; require the same directory depth as the pattern
    return any(fnmatch.fnmatch(path, pat) and path.count("/") == pat.count("/")
               for pat in SELF_MERGE_ALLOW)


def blocked(paths):
    """Changed paths that are NOT allowed to self-merge."""
    return [p for p in paths if not _allowed(p)]


def changed(rev_range):
    """Every path a range touches. Renames/copies count BOTH their old and new
    path (moving lib/ibkr.py into tests/ must not look like a tests change);
    a deleted file counts as changed."""
    out = subprocess.run(["git", "diff", "--name-status", "--no-renames", rev_range],
                         capture_output=True, text=True, check=True)
    paths = []
    for line in out.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            paths += parts[1:]
    return sorted(set(paths))


def main(argv=None):
    rng = (argv or sys.argv[1:] or ["origin/main...HEAD"])[0]
    files = changed(rng)
    bad = blocked(files)
    if bad:
        print("NEEDS APPROVAL — these files may not be self-merged:\n  " + "\n  ".join(bad))
        return 1
    print(f"OK to self-merge: {len(files)} file(s), all on the allowlist")
    return 0


if __name__ == "__main__":
    sys.exit(main())
