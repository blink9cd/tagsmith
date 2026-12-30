"""`undo_media`: the cover before and after an undo, whatever cuts the undo short."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from typing import Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - beside this module
import run_lock  # noqa: E402 - on sys.path through ta_located
import ta_report  # noqa: E402 - import follows the src sys.path bootstrap
import ta_sidecar  # noqa: E402 - import follows the src sys.path bootstrap
import ta_undo  # noqa: E402 - import follows the src sys.path bootstrap
import ts_manifest  # noqa: E402 - import follows the src sys.path bootstrap
from test_ta_media_changes import _CANDIDATE, _JPEG, MediaCase  # noqa: E402
from ts_records import MediaPair  # noqa: E402 - import follows the src sys.path bootstrap

_OLD: Final = af.jpeg_bytes(20, 20)
_NEW: Final = af.jpeg_bytes(40, 40)


class UndoCase(MediaCase):
    """Two tracks with one old cover, given a new one by a run."""

    def undo(self) -> ta_undo.ArtUndoReport:
        """Undo the newest run."""
        return ta_undo.undo_album_art(self.album, None, run_lock.acquire)

    def applied(self, *, sidecar: bool = False) -> None:
        """Build the album, with a folder.jpg if *sidecar*, and apply the new cover."""
        for name in ("01.mp3", "02.mp3"):
            self._mp3(name, [(3, _JPEG, _OLD, "")])
        if sidecar:
            (self.album / "folder.jpg").write_bytes(_OLD)
        self._propose(_NEW)
        self.assertFalse(self._apply(_CANDIDATE).has_errors)

    def forget_media(self) -> None:
        """Make the run one from before snapshots: no `media`, no snapshot files."""
        run_dir = self.one_run()
        run = dataclasses.replace(self.manifest(), media=None)
        ts_manifest.write_manifest(run_dir, run)
        for name in self.snapshots():
            (run_dir / name).unlink()


class UndoMediaTest(UndoCase):
    """A whole undo, of a new run and of one made before snapshots."""

    def test_undo_records_the_cover_it_took_away_and_the_one_it_restored(self) -> None:
        self.applied()
        self.assertFalse(self.undo().has_errors)
        media = self.manifest().undo_media
        self.assertEqual(media, MediaPair("before-undo.jpg", "before.jpg"))
        assert media is not None
        self.assertEqual(self.saved(media.before), _NEW)
        self.assertEqual(self.saved(media.after), _OLD)
        self.assertEqual(self.cover("01.mp3"), _OLD)
        self.assertEqual(self.manifest().media, MediaPair("before.jpg", "after.jpg"))

    def test_undoing_an_added_cover_restores_no_cover(self) -> None:
        self._mp3("01.mp3", [])
        self._propose(_NEW)
        self._apply(_CANDIDATE)
        self.undo()
        self.assertEqual(self.manifest().undo_media, MediaPair("before-undo.jpg", None))

    def test_an_old_run_with_a_sidecar_backup_names_that_backup(self) -> None:
        self.applied(sidecar=True)
        self.forget_media()
        self.assertFalse(self.undo().has_errors)
        self.assertEqual(
            self.manifest().undo_media,
            MediaPair("before-undo.jpg", "sidecar/folder.jpg"),
        )

    def test_an_old_embedded_only_run_saves_the_restored_cover(self) -> None:
        self.applied()
        self.forget_media()
        self.assertFalse(self.undo().has_errors)
        media = self.manifest().undo_media
        self.assertEqual(media, MediaPair("before-undo.jpg", "after-undo.jpg"))
        assert media is not None
        self.assertEqual(self.saved(media.after), _OLD)

    def test_an_old_run_that_added_a_cover_restores_none(self) -> None:
        self._mp3("01.mp3", [])
        self._propose(_NEW)
        self._apply(_CANDIDATE)
        self.forget_media()
        self.undo()
        self.assertEqual(self.manifest().undo_media, MediaPair("before-undo.jpg", None))

    def test_a_run_with_no_sidecar_write_reads_the_tracks(self) -> None:
        self._mp3("01.mp3", [(3, _JPEG, _OLD, "")])
        (self.album / "folder.jpg").write_bytes(_NEW)
        self._propose(_NEW)
        self._apply(_CANDIDATE)
        self.undo()
        media = self.manifest().undo_media
        self.assertEqual(media, MediaPair("before-undo.jpg", "before.jpg"))
        assert media is not None
        self.assertEqual(self.saved(media.before), _NEW)

    def test_a_sidecar_the_run_never_reached_is_not_the_cover_taken_away(self) -> None:
        for name in ("01.mp3", "02.mp3"):
            self._mp3(name, [(3, _JPEG, _OLD, "")])
        (self.album / "folder.jpg").write_bytes(_OLD)
        self._propose(_NEW)

        def interrupt(name: str) -> BaseException | None:
            return KeyboardInterrupt() if name == "02.mp3" else None

        with self.failing_tracks(interrupt):
            self.assertTrue(self._apply(_CANDIDATE).interrupted)
        self.assertFalse(self.undo().has_errors)
        self.assertEqual(
            self.manifest().undo_media,
            MediaPair("before-undo.jpg", "sidecar/folder.jpg"),
        )
        self.assertEqual(self.saved("before-undo.jpg"), _NEW)


class RepeatedUndoTest(UndoCase):
    """The first pre-undo picture is kept until the undo is whole."""

    def test_a_second_undo_changes_neither_record_nor_picture(self) -> None:
        self.applied()
        self.undo()
        first = self.manifest()
        self.undo()
        self.assertEqual(self.manifest(), first)
        self.assertEqual(self.saved("before-undo.jpg"), _NEW)

    def test_undoing_an_already_undone_old_run_records_nothing(self) -> None:
        self.applied()
        self.undo()
        run = dataclasses.replace(self.manifest(), undo_media=None)
        ts_manifest.write_manifest(self.one_run(), run)
        (self.one_run() / "before-undo.jpg").unlink()
        self.undo()
        self.assertIsNone(self.manifest().undo_media)
        self.assertNotIn("before-undo.jpg", self.snapshots())

    def test_nor_does_one_whose_album_has_no_cover_left(self) -> None:
        self._mp3("01.mp3", [])
        self._propose(_NEW)
        self._apply(_CANDIDATE)
        self.undo()
        run = dataclasses.replace(self.manifest(), undo_media=None)
        ts_manifest.write_manifest(self.one_run(), run)
        (self.one_run() / "before-undo.jpg").unlink()
        self.assertFalse(self.undo().has_errors)
        self.assertIsNone(self.manifest().undo_media)

    def test_a_partial_undo_waits_and_its_retry_keeps_the_first_picture(self) -> None:
        self.applied()
        track = self.album / "02.mp3"
        written = track.read_bytes()
        self._mp3("02.mp3", [(3, _JPEG, af.jpeg_bytes(24, 24), "")])
        self.assertTrue(self.undo().has_errors)
        self.assertIsNone(self.manifest().undo_media)
        self.assertEqual(self.saved("before-undo.jpg"), _NEW)
        track.write_bytes(written)
        self.assertFalse(self.undo().has_errors)
        self.assertEqual(
            self.manifest().undo_media, MediaPair("before-undo.jpg", "before.jpg")
        )
        self.assertEqual(self.saved("before-undo.jpg"), _NEW)

    def test_an_undo_that_restores_nothing_leaves_no_picture(self) -> None:
        self.applied()
        for name in ("01.mp3", "02.mp3"):
            self._mp3(name, [(3, _JPEG, af.jpeg_bytes(24, 24), "")])
        (self.album / "folder.jpg").write_bytes(b"edited by hand")
        self.assertTrue(self.undo().has_errors)
        self.assertNotIn("before-undo.jpg", self.snapshots())
        self.assertIsNone(self.manifest().undo_media)

    def test_an_undo_killed_before_the_sidecar_is_finished_by_the_next(self) -> None:
        self.applied()
        with (
            mock.patch.object(ta_sidecar, "undo_sidecars", side_effect=SystemExit),
            self.assertRaises(SystemExit),
        ):
            self.undo()
        self.assertIsNone(self.manifest().undo_media)
        self.assertFalse(self.undo().has_errors)
        self.assertEqual(self.saved("before-undo.jpg"), _NEW)
        self.assertIsNotNone(self.manifest().undo_media)


class SnapshotFailureTest(UndoCase):
    """An undo is never refused for want of a picture; the report says what is missing."""

    def test_the_undo_goes_on_without_its_pictures(self) -> None:
        self.applied()
        with self.failing_saves("before-undo"):
            report = self.undo()
        self.assertFalse(report.has_errors)
        self.assertIn("disk full", report.media_error or "")
        self.assertEqual(self.cover("01.mp3"), _OLD)
        self.assertIsNone(self.manifest().undo_media)
        text = ta_report.format_undo(report, album=self.album, json_out=False)
        self.assertIn("cover pictures not saved: OSError: disk full", text)
        doc = json.loads(ta_report.format_undo(report, album=self.album, json_out=True))
        self.assertIn("disk full", doc["media_error"])

    def test_a_failure_after_the_restore_is_recorded_by_the_next_undo(self) -> None:
        self.applied()
        self.forget_media()
        with self.failing_saves("after-undo"):
            report = self.undo()
        self.assertFalse(report.has_errors)
        self.assertIn("disk full", report.media_error or "")
        self.assertIsNone(self.manifest().undo_media)
        self.assertIsNone(self.undo().media_error)
        self.assertEqual(
            self.manifest().undo_media, MediaPair("before-undo.jpg", "after-undo.jpg")
        )
