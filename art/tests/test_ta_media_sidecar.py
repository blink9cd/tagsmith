"""What a run records when its sidecar is the only cover, or the only thing written."""

from __future__ import annotations

import signal
import sys
from pathlib import Path
from typing import Any, Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - beside this module
import ta_apply  # noqa: E402 - import follows the src sys.path bootstrap
import ta_sidecar  # noqa: E402 - import follows the src sys.path bootstrap
import ts_manifest  # noqa: E402 - import follows the src sys.path bootstrap
from test_ta_media_changes import _CANDIDATE, _JPEG  # noqa: E402 - beside this module
from test_ta_media_undo import _OLD, UndoCase  # noqa: E402 - beside this module
from ts_records import Manifest, MediaPair, RunState  # noqa: E402 - src bootstrap

_COVER: Final = af.jpeg_bytes(32, 32)


class InterruptedSidecarTest(UndoCase):
    """Ctrl-C just after a sidecar-only write still leaves the run's record of it."""

    def setUp(self) -> None:
        """One track whose cover needs nothing but a sidecar."""
        super().setUp()
        self._mp3("01.mp3", [(3, _JPEG, _COVER, "")])

    def interrupted_apply(self) -> ta_apply.ArtApplyReport:
        """Apply, with a real Ctrl-C arriving as the sidecar write ends."""
        real = ta_sidecar.write_sidecars

        def write(*args: Any) -> Any:
            entries = real(*args)
            signal.raise_signal(signal.SIGINT)
            return entries

        with mock.patch.object(ta_sidecar, "write_sidecars", write):
            return self._apply()

    def test_media_and_notes_are_saved_and_the_run_stays_incomplete(self) -> None:
        self.assertTrue(self.interrupted_apply().interrupted)
        self.assertEqual((self.album / "folder.jpg").read_bytes(), _COVER)
        run = self.manifest()
        self.assertEqual(run.state, RunState.BACKED_UP)
        self.assertEqual(run.notes, ("Created folder.jpg",))
        self.assertEqual(run.media, MediaPair("before.jpg", "after.jpg"))
        self.assertFalse(self.undo().has_errors)
        self.assertFalse((self.album / "folder.jpg").exists())
        self.assertEqual(
            self.manifest().undo_media, MediaPair("before-undo.jpg", "before.jpg")
        )

    def test_a_record_that_cannot_be_saved_is_reported(self) -> None:
        real = ts_manifest.write_manifest

        def failing(run_dir: Path, manifest: Manifest) -> None:
            if manifest.notes:
                raise OSError("no space")
            real(run_dir, manifest)

        with mock.patch.object(ts_manifest, "write_manifest", failing):
            report = self.interrupted_apply()
        self.assertTrue(report.interrupted)
        self.assertIn("no space", report.record_error or "")
        self.assertIsNone(report.sidecar_error)


class BareTracksTest(UndoCase):
    """Bare tracks beside a folder.jpg are an album with a cover."""

    def test_a_sidecar_left_as_it_was_is_the_before_picture(self) -> None:
        self._mp3("01.mp3", [])
        (self.album / "folder.jpg").write_bytes(_OLD)
        self._propose(_OLD)
        self.assertFalse(self._apply(_CANDIDATE).has_errors)
        self.assertEqual(self.manifest().media, MediaPair("before.jpg", "after.jpg"))
        self.assertEqual(self.saved("before.jpg"), _OLD)
        self.assertFalse(self.undo().has_errors)
        self.assertEqual(
            self.manifest().undo_media, MediaPair("before-undo.jpg", "before.jpg")
        )
