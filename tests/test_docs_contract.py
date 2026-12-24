"""Docs and skills must match the code: every function and config key they cite exists."""
import glob
import importlib
import os
import re

import pytest
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOCS = sorted(glob.glob(os.path.join(ROOT, ".claude", "**", "*.md"), recursive=True)
              + [os.path.join(ROOT, f) for f in ("CLAUDE.md", "README.md")]
              + glob.glob(os.path.join(ROOT, "docs", "*.md")))


def _text(p):
    return open(p, encoding="utf-8").read()


def _refs():
    out = set()
    for p in DOCS:
        t = _text(p)
        for mod, name in re.findall(r"\blib\.(\w+)\.(\w+)", t):
            out.add((os.path.relpath(p, ROOT), mod, name))
        for mod, names in re.findall(r"from lib\.(\w+) import ([\w, ]+)", t):
            for n in re.split(r"[,\s]+", names.strip()):
                if n:
                    out.add((os.path.relpath(p, ROOT), mod, n))
    return sorted(out)


@pytest.mark.parametrize("doc, mod, name", _refs())
def test_cited_function_exists(doc, mod, name):
    m = importlib.import_module(f"lib.{mod}")
    assert hasattr(m, name), f"{doc} cites lib.{mod}.{name}, which does not exist"


def _config():
    risk = yaml.safe_load(open(os.path.join(ROOT, "config", "risk.yaml")))
    strat = yaml.safe_load(open(os.path.join(ROOT, "config", "strategy.yaml")))
    return risk, strat


def _has(tree, path):
    for part in path:
        if not isinstance(tree, dict) or part not in tree:
            return False
        tree = tree[part]
    return True


SECTIONS = None


def _key_refs():
    risk, strat = _config()
    sections = set(risk) | set(strat)
    out = set()
    for p in DOCS:
        for tok in re.findall(r"`([a-z_]+(?:\.[a-z_0-9]+)+)`", _text(p)):
            parts = tok.split(".")
            if parts[0] in ("risk", "strategy") and len(parts) > 2:
                parts = parts[1:]
            if parts[0] in sections and not tok.startswith("lib."):
                out.add((os.path.relpath(p, ROOT), ".".join(parts)))
    return sorted(out)


@pytest.mark.parametrize("doc, key", _key_refs())
def test_cited_config_key_exists(doc, key):
    risk, strat = _config()
    parts = key.split(".")
    assert _has(risk, parts) or _has(strat, parts), f"{doc} cites `{key}`, not in config/*.yaml"


def test_skills_have_frontmatter():
    for p in glob.glob(os.path.join(ROOT, ".claude", "skills", "*", "SKILL.md")):
        head = _text(p).split("---")[1]
        meta = yaml.safe_load(head)
        assert meta["name"] == os.path.basename(os.path.dirname(p))
        assert meta.get("description")


INVARIANT_PHRASES = ["transmit=False", "LIVE — real money", "allow_live", "no_exit_at_loss",
                     "Catastrophic stop", "position_size", "Never hardcode"]


@pytest.mark.parametrize("phrase", INVARIANT_PHRASES)
def test_claude_md_keeps_invariants(phrase):
    assert phrase in _text(os.path.join(ROOT, "CLAUDE.md")), f"CLAUDE.md lost invariant text: {phrase}"


HARDCODED = re.compile(r"(early close (?:on|at) \w+ \d|closes? (?:at )?1(?::00)? ?PM|"
                       r"\b(?:Thanksgiving|Christmas Eve|Black Friday)\b.*\b(?:close|half)|"
                       r"half[- ]day (?:on|is) \w+ \d)", re.I)


def test_no_hardcoded_half_days_in_skills():
    bad = []
    for p in glob.glob(os.path.join(ROOT, ".claude", "**", "*.md"), recursive=True):
        for i, line in enumerate(_text(p).splitlines(), 1):
            if HARDCODED.search(line):
                bad.append(f"{os.path.relpath(p, ROOT)}:{i}: {line.strip()[:100]}")
    assert not bad, "hardcoded schedule (use lib.realtime / lib.hours):\n" + "\n".join(bad)
