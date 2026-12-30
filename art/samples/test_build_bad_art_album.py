"""The sample builder: its album scans to exactly the findings the README promises."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE), str(_HERE.parent), str(_HERE.parent / "tests")]

import art  # noqa: E402 - import follows the sys.path bootstrap
import build_bad_art_album as build  # noqa: E402 - beside this module

#: The checks the README promises the built album shows, and no others.
_PROMISED = {
    "not_square",
    "has_metadata",
    "several_images",
    "tracks_differ",
    "sidecar_missing",
}


class BuildSampleTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def _scan(self, album: Path) -> list[dict[str, str]]:
        env = {"HOME": str(self.root), "XDG_CONFIG_HOME": str(self.root / "cfg")}
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, env),
            contextlib.redirect_stdout(out),
        ):
            code = art.main(["--album", str(album), "--mode", "scan", "--json"])
        self.assertEqual(code, 0)
        findings: list[dict[str, str]] = json.loads(out.getvalue())["findings"]
        return findings

    def test_the_album_shows_the_promised_findings(self) -> None:
        album = self.root / "Bad Art Album"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(build.main(["--output", str(album)]), 0)
        findings = self._scan(album)
        self.assertEqual({f["check"] for f in findings}, _PROMISED)
        mismatch = next(f for f in findings if f["check"] == "not_square")
        self.assertIn("big mismatch", mismatch["detail"].lower())
        self.assertEqual(len(list(album.glob("*.mp3"))), 3)

    def test_an_existing_output_is_refused(self) -> None:
        album = self.root / "there"
        album.mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(build.main(["--output", str(album)]), 2)
        self.assertIn("exists", err.getvalue())

    def test_help_shows_defaults(self) -> None:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            build.main(["--help"])
        self.assertIn("--output", out.getvalue())


if __name__ == "__main__":  # pragma: no cover - test suite entry point
    unittest.main()
