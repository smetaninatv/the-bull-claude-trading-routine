"""Every lib module imports (a syntax error anywhere breaks the whole desk)."""
import glob
import importlib
import os

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODS = sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(ROOT, "lib", "*.py"))
              if not p.endswith("__init__.py"))


@pytest.mark.parametrize("mod", MODS)
def test_imports(mod):
    importlib.import_module(f"lib.{mod}")
