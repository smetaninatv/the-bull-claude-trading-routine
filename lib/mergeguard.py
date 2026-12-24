"""Which PRs the Saturday review may merge on its own.

A fix is "non-critical" ONLY if every file it changes matches SELF_MERGE_ALLOW.
Anything else — order code, stops/indicators, screening, sizing, config, rules
text, skills, CLAUDE.md, CI — needs the user's merge. This is a path check,
not the agent's judgement (safety review on PR #18).

  python -m lib.mergeguard origin/main...HEAD    # exit 0 = may self-merge, 1 = needs approval
"""
import fnmatch
import subprocess
import sys

SELF_MERGE_ALLOW = (
    "evals/picks/*.json",
    "evals/strategy/bars/*",
    "tests/*",
    "docs/TESTING.md",
    "docs/CLOUD.md",
    "README.md",
    "lib/runlog.py",
    "lib/runreview.py",
    "lib/cleanup.py",
    "lib/scorecard.py",
    "lib/health.py",
    "lib/yahoo.py",
)


def blocked(paths):
    """Changed paths that are NOT allowed to self-merge."""
    return [p for p in paths if not any(fnmatch.fnmatch(p, pat) for pat in SELF_MERGE_ALLOW)]


def changed(rev_range):
    out = subprocess.run(["git", "diff", "--name-only", rev_range], capture_output=True, text=True, check=True)
    return [line for line in out.stdout.splitlines() if line.strip()]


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
