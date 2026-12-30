"""Shared fixture for the apply and undo tests: a temporary album and the wiring."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import run_lock  # noqa: E402 - on sys.path through ta_located
import ta_apply  # noqa: E402 - import follows the src sys.path bootstrap
import ta_proposal  # noqa: E402 - import follows the src sys.path bootstrap
from ta_plan import ApplyOptions  # noqa: E402 - import follows the src sys.path bootstrap
from ta_rules import ArtRules  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import CropKind, MatchKind, SourceName  # noqa: E402

_TAGS = {"TPE2": "Band", "TALB": "Record", "TIT2": "Song"}
_RULES = ArtRules(min_px=16)


def _candidate_record() -> ta_proposal.Proposal:
    return ta_proposal.Proposal(
        SourceName.APPLE,
        "Band",
        "Record",
        "https://img.example/a.jpg",
        MatchKind.EXACT,
        40,
        40,
        False,
        "2026-12-14T00:00:00+00:00",
        "0" * 64,
        CropKind.NONE,
        (),
    )


class _Base(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.album = Path(self._tmp.name).resolve() / "Record"
        self.album.mkdir()
        self.wiring = ta_apply.ApplyWiring(
            acquire_lock=run_lock.acquire,
            now=lambda: datetime(2026, 12, 14, tzinfo=UTC),
            run=lambda *_a: b"",
            which=lambda _n: None,
        )

    def _snapshot(self) -> dict[str, bytes]:
        return {
            p.name: p.read_bytes() for p in sorted(self.album.iterdir()) if p.is_file()
        }

    def _mp3(self, name: str, pictures: list[tuple[int, str, bytes, str]]) -> None:
        af.write_mp3_with_pictures(self.album / name, pictures, frames=_TAGS)

    def _apply(
        self, options: ApplyOptions = ApplyOptions(), *, dry_run: bool = False
    ) -> ta_apply.ArtApplyReport:
        return ta_apply.apply_album_art(
            self.album, _RULES, options, self.wiring, dry_run=dry_run
        )

    def _propose(self, data: bytes) -> None:
        ta_proposal.write_proposal(
            self.album, _candidate_record(), {"proposal.jpg": data}
        )
