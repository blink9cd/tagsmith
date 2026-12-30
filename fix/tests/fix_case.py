"""Shared fixture for the fix tests: a temporary album, redirected config, the wiring.

Every album is built here from the album and art tests' own fixtures, every picture is
drawn in memory, and every name is invented. The network is a `FakeFetch`, so no socket
opens. Importers need nothing on `sys.path` first: this module puts the tool, its
`src/`, and both halves' test folders there.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

_HERE = Path(__file__).resolve().parent
_TOOL = _HERE.parent
_PROJECT = _TOOL.parent
sys.path[:0] = [
    str(_TOOL),
    str(_TOOL / "src"),
    str(_HERE),
    str(_PROJECT / "art" / "tests"),
    str(_PROJECT / "album" / "tests"),
]

import fix  # noqa: E402 - import follows the sys.path bootstrap
import art_fixtures as af  # noqa: E402 - on sys.path through the bootstrap above
import run_lock  # noqa: E402 - on sys.path through fix's bootstrap
import ta_sources_config  # noqa: E402 - on sys.path through fix's bootstrap
import ta_modes  # noqa: E402 - on sys.path through fix's bootstrap

#: The rules every case runs with: drop `TENC`, and a minimum the 990 px cover passes.
RULES_TEXT: Final = """\
schema = 1

[fields]
remove = ["TENC"]

[art]
min_px = 900
"""
#: The album's tags: an album artist and album, so find has a query.
TAGS: Final = {"TPE2": "Example Band", "TALB": "First Record"}
#: Where the fake Deezer search answers.
DEEZER: Final = "https://api.deezer.com/"
#: Where the fake Deezer search says its one cover is.
COVER_URL: Final = "https://img.example/cover.jpg"
#: The front cover picture type in an APIC frame.
FRONT: Final = 3
#: The first instant the ticking clock gives.
START: Final = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)
#: The fix record's run id: the clock's first reading.
FIRST_ID: Final = "20261215T100000Z"


def deezer_reply(url: str = COVER_URL) -> bytes:
    """Deezer's search answer naming one matching album whose cover is at *url*."""
    row = {
        "title": TAGS["TALB"],
        "artist": {"name": TAGS["TPE2"]},
        "cover_xl": url,
        "nb_tracks": 1,
    }
    return json.dumps({"data": [row]}).encode()


def sha256(path: Path) -> str:
    """The SHA-256 of *path*'s bytes, to prove a step left it alone."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Clock:
    """A clock one second later at every reading, so each run gets its own id."""

    def __init__(self) -> None:
        """Start at `START`."""
        self.readings = 0

    def __call__(self) -> datetime:
        """The next reading."""
        self.readings += 1
        return START + timedelta(seconds=self.readings - 1)


class FixCase(unittest.TestCase):
    """A temporary album, a redirected HOME, rules and sources files, and the wiring."""

    def setUp(self) -> None:
        """Make the album folder, the redirected config, and the rules and sources."""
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
        self.album = root / "First Record"
        self.album.mkdir()
        self.rules = self.home / "rules.toml"
        self.rules.write_text(RULES_TEXT, encoding="utf-8", newline="\n")
        self.sources = self.home / "sources.toml"
        self.write_sources(on=("deezer",))
        self.clock = Clock()

    def write_sources(self, *, on: Sequence[str]) -> None:
        """Write `sources.toml` (mode 600) with only the sources in *on* enabled."""
        text = "".join(
            f"[{name}]\nenabled = {'true' if name in on else 'false'}\n"
            for name in ta_sources_config.SOURCE_ORDER
        )
        self.sources.write_text(text, encoding="utf-8", newline="\n")
        os.chmod(self.sources, 0o600)

    def track(
        self,
        name: str = "01.mp3",
        cover: bytes | None = None,
        *,
        tenc: bool = False,
        mime: str = "image/jpeg",
    ) -> Path:
        """Write one track with *cover* as its front cover (none when None)."""
        frames: dict[str, str] = dict(TAGS)
        if tenc:
            frames["TENC"] = "Example Encoder"
        pictures = [] if cover is None else [(FRONT, mime, cover, "")]
        return af.write_mp3_with_pictures(self.album / name, pictures, frames=frames)

    def clean_track(self, cover: bytes, *, tenc: bool = False) -> Path:
        """A track carrying *cover*, with the matching `folder.jpg` beside it."""
        (self.album / "folder.jpg").write_bytes(cover)
        return self.track(cover=cover, tenc=tenc)

    def wiring(self, fetch: af.FakeFetch | None = None) -> ta_modes.Wiring:
        """Wiring with the ticking clock, no tools, and *fetch* as the only network."""
        return ta_modes.Wiring(
            acquire_lock=run_lock.acquire,
            now=self.clock,
            environ=self.environ,
            fetch=fetch or af.FakeFetch({}),
            run=lambda *_a: b"",
            which=lambda _n: None,
            version="0.0.0",
        )

    def run_fix(
        self, *argv: str, fetch: af.FakeFetch | None = None
    ) -> tuple[int, str, str]:
        """Run `fix.main` on the album with the case's rules and sources, and *argv*."""
        out, err = io.StringIO(), io.StringIO()
        given = [
            "--album",
            str(self.album),
            "--rules",
            str(self.rules),
            "--sources",
            str(self.sources),
            *argv,
        ]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = fix.main(given, wiring=self.wiring(fetch), prog="fix")
        return code, out.getvalue(), err.getvalue()

    @staticmethod
    def counts(out: str) -> str:
        """The report's counts line."""
        return next(
            line for line in out.splitlines() if line.startswith("tags changed ")
        )

    def fix_runs(self) -> list[Path]:
        """Every fix record folder under the album."""
        folder = self.album / ".tagsmith" / "fix"
        return sorted(folder.iterdir()) if folder.is_dir() else []

    def symlink_or_skip(
        self, link: Path, target: Path | str, *, target_is_directory: bool = False
    ) -> None:
        """Create a symlink or skip on unprivileged Windows (WinError 1314)."""
        try:
            link.symlink_to(target, target_is_directory=target_is_directory)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 1314:
                self.skipTest("symlinks require privilege on Windows")
            raise

    def record(self) -> dict[str, Any]:
        """The one fix record's contents."""
        (run_dir,) = self.fix_runs()
        loaded: dict[str, Any] = json.loads(
            (run_dir / "record.json").read_text(encoding="utf-8")
        )
        return loaded


def zero_counts(*, undo_tags: int = 0, undo_art: int = 0, **given: int) -> str:
    """The counts line with every field zero but those *given* (by group name)."""
    fields = (
        ("tags changed", "tags"),
        ("art changed", "art"),
        ("errors", "errors"),
        ("shrink", "shrink"),
        ("square", "square"),
        ("square big", "square_big"),
        ("proposed", "proposed"),
        ("proposed big", "proposed_big"),
        ("no cover found", "not_found"),
        ("shared", "shared"),
        ("shared small", "shared_small"),
        ("shared small unfound", "shared_small_unfound"),
        ("coverless", "coverless"),
        ("small unfound", "small_unfound"),
    )
    parts = [f"{label} {given.get(group, 0)}" for label, group in fields]
    parts += [f"undo tags {undo_tags}", f"undo art {undo_art}"]
    return " · ".join(parts)
