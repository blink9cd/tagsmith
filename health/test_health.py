"""Aggregator for the health tool's tests.

`check_all` prunes `tests/` and `src/` by name and discovers tests through this file, so
`load_tests` folds every `test_*.py` module under `tests/` into this module's suite.
"""

from __future__ import annotations

import unittest
from pathlib import Path

_TOOL_ROOT = Path(__file__).resolve().parent


def load_tests(
    loader: unittest.TestLoader, standard: unittest.TestSuite, _pattern: str | None
) -> unittest.TestSuite:
    """Return this module's own tests plus every module under `tests/`."""
    suite_dir = _TOOL_ROOT / "tests"
    standard.addTests(
        loader.discover(
            str(suite_dir), pattern="test_*.py", top_level_dir=str(suite_dir)
        )
    )
    return standard


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
