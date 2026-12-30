"""Tests for `tas_accept`: library-wide art backup accept, dry-run, skips, and refusals."""

from __future__ import annotations

import json
import os
import sys
import unittest
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import tas_fixtures as fx  # noqa: E402 - beside this module
import ak_sweep_base  # noqa: E402 - on sys.path through tas_located
import run_lock  # noqa: E402 - on sys.path through tas_located
import ta_apply  # noqa: E402 - on sys.path through tas_located
import ta_plan  # noqa: E402 - on sys.path through tas_located
import tas_accept  # noqa: E402 - module under test
import tas_ledger  # noqa: E402 - on sys.path through tas_located
from ta_layout import ART_RUN_FOLDER, PROPOSAL_DIR  # noqa: E402 - on sys.path
from ta_rules import ArtRules  # noqa: E402 - on sys.path through tas_located

_NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=UTC)


def _apply_art(album: Path) -> None:
    """Run a real picture-unchanged art apply on *album* so `.tagsmith-art/` exists."""
    seams = ta_apply.ApplyWiring(
        acquire_lock=run_lock.acquire,
        now=lambda: _NOW,
        run=lambda *_a: b"",
        which=lambda _n: None,
    )
    report = ta_apply.apply_album_art(
        album,
        ArtRules(min_px=16),
        ta_plan.ApplyOptions(),
        seams,
        dry_run=False,
    )
    assert report.run_id is not None
    assert (album / ART_RUN_FOLDER).is_dir()


def _symlink_or_skip(
    case: unittest.TestCase,
    link: Path,
    target: Path | str,
    *,
    target_is_directory: bool = False,
) -> None:
    """Create a symlink or skip the test on unprivileged Windows (WinError 1314)."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            case.skipTest("symlinks require privilege on Windows")
        raise


class RealWiringTest(unittest.TestCase):
    def test_real_accept_wiring_binds_production_seams(self) -> None:
        wiring = tas_accept.real_accept_wiring()
        self.assertIs(wiring.acquire_lock, run_lock.acquire)
        self.assertIs(wiring.environ, os.environ)
        self.assertIs(wiring.now().tzinfo, UTC)
        self.assertIsNone(wiring.delete)


class AcceptSweepTest(fx.LibraryCase):
    """Exercise `tas_accept.run_accept_sweep` and its text/JSON formatters."""

    def setUp(self) -> None:
        super().setUp()
        self.dirty = fx.dirty_album(self.library, "Band", "WithRun")
        self.clean = fx.clean_album(self.library, "Band", "NoRun")
        _apply_art(self.dirty)

    def _wiring(
        self, *, delete: tas_accept.ak_accept.Delete | None = None
    ) -> tas_accept.AcceptWiring:
        return tas_accept.AcceptWiring(
            acquire_lock=run_lock.acquire,
            now=lambda: _NOW,
            environ=self.env,
            delete=delete,
        )

    def test_dry_run_previews_without_deleting_and_formats_hint(self) -> None:
        sections: list[str] = []
        notices: list[str] = []
        tally = tas_accept.run_accept_sweep(
            self.library,
            dry_run=True,
            wiring=self._wiring(),
            prog="art-sweep",
            emit=sections.append,
            notice=notices.append,
        )
        self.assertFalse(tally.failed)
        self.assertEqual((tally.albums, tally.cleared, tally.no_run), (2, 1, 1))
        self.assertTrue((self.dirty / ART_RUN_FOLDER).is_dir())
        self.assertEqual(len(sections), 1)
        self.assertIn("Band/WithRun", sections[0])
        self.assertIn(ART_RUN_FOLDER, sections[0])

        summary = tas_accept.format_accept_sweep_text(tally)
        self.assertIn("albums 2", summary)
        self.assertIn("would clear 1", summary)
        self.assertIn("no run 1", summary)
        self.assertIn(f"remove {ART_RUN_FOLDER}/", summary)

        payload = json.loads(tas_accept.format_accept_sweep_json(self.library, tally))
        self.assertEqual(payload["mode"], "accept")
        self.assertTrue(payload["dry_run"])
        self.assertEqual(payload["cleared"], 1)
        self.assertEqual(payload["no_run"], 1)

    def test_apply_archives_manifests_and_removes_art_run_folder(self) -> None:
        (self.dirty / ART_RUN_FOLDER / PROPOSAL_DIR).mkdir()
        sections: list[str] = []
        notices: list[str] = []
        tally = tas_accept.run_accept_sweep(
            self.library,
            dry_run=False,
            wiring=self._wiring(),
            prog="art-sweep",
            emit=sections.append,
            notice=notices.append,
        )
        self.assertFalse(tally.failed)
        self.assertEqual((tally.albums, tally.cleared, tally.no_run), (2, 1, 1))
        self.assertFalse((self.dirty / ART_RUN_FOLDER).exists())
        self.assertEqual(len(sections), 1)
        self.assertIn("discarded the pending proposal", sections[0])

        accepted_root = self.root / "state" / "tagsmith-art" / "accepted"
        self.assertEqual(len(list(accepted_root.iterdir())), 1)

        summary = tas_accept.format_accept_sweep_text(tally)
        self.assertIn("cleared 1", summary)
        self.assertNotIn("dry run only", summary)

    def test_emit_none_suppresses_per_album_sections(self) -> None:
        tally = tas_accept.run_accept_sweep(
            self.library,
            dry_run=True,
            wiring=self._wiring(),
            prog="art-sweep",
            emit=None,
            notice=lambda _m: None,
        )
        self.assertEqual((tally.albums, tally.cleared, tally.no_run), (2, 1, 1))

    def test_linked_album_is_skipped_and_left_untouched(self) -> None:
        outside = fx.dirty_album(self.root / "Elsewhere", "Other", "Linked")
        _apply_art(outside)
        _symlink_or_skip(
            self, self.library / "Band" / "Linked", outside, target_is_directory=True
        )
        notices: list[str] = []
        tally = tas_accept.run_accept_sweep(
            self.library,
            dry_run=False,
            wiring=self._wiring(),
            prog="art-sweep",
            emit=None,
            notice=notices.append,
        )
        self.assertFalse(tally.failed)
        self.assertEqual((tally.albums, tally.cleared, tally.skipped), (3, 1, 1))
        self.assertTrue((outside / ART_RUN_FOLDER).is_dir())
        self.assertTrue(any("Linked" in line for line in notices))

    def test_per_album_refusal_does_not_abort_sweep(self) -> None:
        bad = fx.dirty_album(self.library, "Band", "BadRun")
        _apply_art(bad)
        (bad / ART_RUN_FOLDER / "stray.txt").write_text(
            "oops", encoding="utf-8", newline="\n"
        )
        tally = tas_accept.run_accept_sweep(
            self.library,
            dry_run=False,
            wiring=self._wiring(),
            prog="art-sweep",
            emit=None,
            notice=lambda _m: None,
        )
        self.assertTrue(tally.failed)
        self.assertEqual(
            (tally.albums, tally.cleared, tally.refused_albums, tally.no_run),
            (3, 1, 1, 1),
        )
        self.assertFalse((self.dirty / ART_RUN_FOLDER).exists())
        self.assertTrue((bad / ART_RUN_FOLDER).is_dir())

    def test_delete_error_is_tallied_as_error(self) -> None:
        def boom(_path: Path) -> None:
            raise OSError("cannot delete")

        tally = tas_accept.run_accept_sweep(
            self.library,
            dry_run=False,
            wiring=self._wiring(delete=boom),
            prog="art-sweep",
            emit=None,
            notice=lambda _m: None,
        )
        self.assertTrue(tally.failed)
        self.assertEqual((tally.cleared, tally.errors), (0, 1))

    def test_unlistable_artist_emits_notice(self) -> None:
        unreadable = self.library / "NoAccess"
        unreadable.mkdir()
        real_iterdir = Path.iterdir

        def refuse(path: Path) -> Iterator[Path]:
            if path == unreadable:
                raise PermissionError(13, "Permission denied", str(path))
            return real_iterdir(path)

        notices: list[str] = []
        with mock.patch.object(Path, "iterdir", refuse):
            tas_accept.run_accept_sweep(
                self.library,
                dry_run=True,
                wiring=self._wiring(),
                prog="art-sweep",
                emit=None,
                notice=notices.append,
            )
        self.assertTrue(any("skipped artist NoAccess" in line for line in notices))

    def test_held_art_sweep_lock_raises(self) -> None:
        ledger = tas_ledger.ledger_path(self.library, self.env)
        with (
            ak_sweep_base.held(ak_sweep_base.lock_path(ledger)),
            self.assertRaises(ak_sweep_base.SweepLockError),
        ):
            tas_accept.run_accept_sweep(
                self.library,
                dry_run=True,
                wiring=self._wiring(),
                prog="art-sweep",
                emit=None,
                notice=lambda _m: None,
            )


if __name__ == "__main__":
    unittest.main()
