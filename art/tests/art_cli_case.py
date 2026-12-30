"""Shared fixture for the CLI tests: a temporary album, redirected config, the wiring."""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent), str(_HERE.parent / "src"), str(_HERE)]

import art  # noqa: E402 - import follows the sys.path bootstrap
import art_fixtures as af  # noqa: E402 - beside this module
import run_lock  # noqa: E402 - on sys.path through art's bootstrap
import ta_modes  # noqa: E402 - on sys.path through art's bootstrap


class CliCase(unittest.TestCase):
    """A temporary album, a redirected HOME (ruling P8), and the wiring."""

    def setUp(self) -> None:
        """Build the album and the redirected config folders."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name).resolve()
        self.home = root / "home"
        self.home.mkdir()
        self.environ = {
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_STATE_HOME": str(self.home / "state"),
        }
        self.album = root / "Record"
        self.album.mkdir()
        af.write_mp3_with_pictures(
            self.album / "01.mp3",
            [(3, "image/png", af.png_bytes(32, 32, text="scan"), "")],
            frames={"TPE2": "Band", "TALB": "Record"},
        )

    def wiring(self, fetch: af.FakeFetch | None = None) -> ta_modes.Wiring:
        """Wiring with a fixed clock, no tools, and *fetch* as the only network."""
        return ta_modes.Wiring(
            acquire_lock=run_lock.acquire,
            now=lambda: datetime(2026, 12, 14, tzinfo=UTC),
            environ=self.environ,
            fetch=fetch or af.FakeFetch({}),
            run=lambda *_a: b"",
            which=lambda _n: None,
            version="0.0.0",
        )

    def run_art(
        self, *argv: str, fetch: af.FakeFetch | None = None
    ) -> tuple[int, str, str]:
        """Run `art.main` on the album with *argv*: exit code, stdout, stderr."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = art.main(
                ["--album", str(self.album), *argv], wiring=self.wiring(fetch)
            )
        return code, out.getvalue(), err.getvalue()
