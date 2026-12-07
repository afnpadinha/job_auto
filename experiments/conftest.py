"""Lets the experiment tests use the fake internet of the apply-link tests."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "tests" / "apply_link"))
