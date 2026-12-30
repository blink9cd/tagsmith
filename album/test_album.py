"""Entry-point bootstrap smoke tests and `load_tests` hook for `projects/tagsmith/album/`.

`check_all` prunes `tests/` and `src/` by name and discovers tests through this file, so
`load_tests` folds every `test_*.py` module under `tests/` into this module's suite.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_TOOL_ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(_TOOL_ROOT), str(_TOOL_ROOT / "tests")]

import album  # noqa: E402 - import follows the sys.path bootstrap above

#: Maximum seconds allowed for the isolated interpreter bootstrap probe.
_PROBE_TIMEOUT_S = 60


def _grouped_suite() -> unittest.TestSuite:
    """Discover every `test_*.py` module under `tests/`."""
    suite_dir = _TOOL_ROOT / "tests"
    return unittest.TestLoader().discover(
        str(suite_dir), pattern="test_*.py", top_level_dir=str(suite_dir)
    )


class AlbumBootstrapTest(unittest.TestCase):
    """Importing `album` puts `src/` and shared libraries on `sys.path`."""

    def test_src_dir_points_beside_entry_point(self) -> None:
        self.assertEqual(album.SRC_DIR, _TOOL_ROOT / "src")

    def test_isolated_import_and_help_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "found.txt"
            probe = (
                "import sys, pathlib; sys.path.insert(0, sys.argv[1]); "
                "import album, ts_modes; "
                "pathlib.Path(sys.argv[2]).write_text("
                "ts_modes.__file__, encoding='utf-8')"
            )
            subprocess.run(
                [sys.executable, "-B", "-I", "-c", probe, str(_TOOL_ROOT), str(report)],
                check=True,
                cwd=tmp,
                timeout=_PROBE_TIMEOUT_S,
            )
            self.assertEqual(
                Path(report.read_text(encoding="utf-8")).parent, album.SRC_DIR
            )

            help_out = Path(tmp) / "help.txt"
            help_probe = (
                "import sys, pathlib; sys.path.insert(0, sys.argv[1]); "
                "import album; "
                "pathlib.Path(sys.argv[2]).write_text("
                "album.build_parser('album.py').format_help(), "
                "encoding='utf-8', newline='\\n')"
            )
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "-I",
                    "-c",
                    help_probe,
                    str(_TOOL_ROOT),
                    str(help_out),
                ],
                check=True,
                cwd=tmp,
                timeout=_PROBE_TIMEOUT_S,
            )
            help_text = help_out.read_text(encoding="utf-8")
            self.assertIn("--album", help_text)
            self.assertIn("--mode", help_text)
            self.assertIn("(default: scan)", help_text)
            self.assertIn("Prerequisites:", help_text)
            self.assertNotIn("tag_refresh", help_text)


def load_tests(
    _loader: unittest.TestLoader, tests: unittest.TestSuite, _pattern: str | None
) -> unittest.TestSuite:
    """Fold every grouped suite in `tests/` beside this module's tests."""
    return unittest.TestSuite([tests, _grouped_suite()])


if __name__ == "__main__":
    unittest.main()
