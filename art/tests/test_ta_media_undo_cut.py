"""`undo_media` tells what the undo took away and put back, or is absent.

The runs and undos here were cut short, failed in part, or changed nothing.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - beside this module
import ta_plan  # noqa: E402 - import follows the src sys.path bootstrap
import ta_undo  # noqa: E402 - import follows the src sys.path bootstrap
from ta_plan import ApplyOptions  # noqa: E402 - import follows the src sys.path bootstrap
from test_ta_media_changes import _CANDIDATE, _JPEG  # noqa: E402 - beside this module
from test_ta_media_undo import _NEW, _OLD, UndoCase  # noqa: E402 - beside this module

_OTHER: Final = af.jpeg_bytes(28, 28)
_NAMES: Final = ("01.mp3", "02.mp3", "03.mp3")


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


class CutCase(UndoCase):
    """Three tracks with one old cover, so a changed track can be in the minority."""

    def three(self, *, sidecar: bytes | None = None) -> None:
        """Build the album, with *sidecar* as its folder.jpg, and propose the new cover."""
        for name in _NAMES:
            self._mp3(name, [(3, _JPEG, _OLD, "")])
        if sidecar is not None:
            (self.album / "folder.jpg").write_bytes(sidecar)
        self._propose(_NEW)

    def interrupted_at(self, stop: str) -> None:
        """Apply the new cover, with Ctrl-C at track *stop*."""

        def interrupt(name: str) -> BaseException | None:
            return KeyboardInterrupt() if name == stop else None

        with self.failing_tracks(interrupt):
            self.assertTrue(self._apply(_CANDIDATE).interrupted)

    def failed_at(self, *names: str) -> None:
        """Apply the new cover, with each of *names* failing."""
        with self.failing_tracks(
            lambda name: OSError("denied") if name in names else None
        ):
            self.assertTrue(self._apply(_CANDIDATE).has_errors)

    def undo_holding(self, *names: str) -> dict[str, bytes]:
        """Undo with *names* edited since the run; return their bytes before the edit."""
        written = {n: (self.album / n).read_bytes() for n in names}
        for name in names:
            self._mp3(name, [(3, _JPEG, af.jpeg_bytes(24, 24), "")])
        self.assertTrue(self.undo().has_errors)
        return written

    def put(self, files: dict[str, bytes]) -> None:
        """Write *files* back into the album."""
        for name, data in files.items():
            (self.album / name).write_bytes(data)

    def assert_pictures(self, before: bytes, after: bytes) -> None:
        """The recorded `undo_media` shows *before* taken away and *after* put back."""
        media = self.manifest().undo_media
        assert media is not None
        self.assertEqual(self.saved(media.before), before, "before")
        self.assertEqual(self.saved(media.after), after, "after")

    def assert_nothing_recorded(self) -> None:
        """No `undo_media`, and no pre-undo picture left behind."""
        self.assertIsNone(self.manifest().undo_media)
        self.assertNotIn("before-undo.jpg", self.snapshots())


class MinorityTest(CutCase):
    """The cover taken away is the run's, however few tracks it reached."""

    def test_a_run_interrupted_after_one_of_three_tracks(self) -> None:
        self.three()
        self.interrupted_at("02.mp3")
        self.assertFalse(self.undo().has_errors)
        self.assert_pictures(_NEW, _OLD)

    def test_a_run_whose_first_two_tracks_failed(self) -> None:
        self.three()
        self.failed_at("01.mp3", "02.mp3")
        self.assertFalse(self.undo().has_errors)
        self.assert_pictures(_NEW, _OLD)

    def test_a_sidecar_never_rewritten_is_not_the_cover_put_back(self) -> None:
        self.three(sidecar=_OTHER)
        self.interrupted_at("02.mp3")
        self.assertFalse(self.undo().has_errors)
        self.assert_pictures(_NEW, _OLD)


class NothingChangedTest(CutCase):
    """An undo that leaves the album byte for byte as it was records nothing."""

    def test_every_track_failed_beside_a_differing_sidecar(self) -> None:
        self.three(sidecar=_OTHER)
        self.failed_at(*_NAMES)
        before = self._snapshot()
        self.assertFalse(self.undo().has_errors)
        self.assertEqual(self._snapshot(), before)
        self.assert_nothing_recorded()

    def test_a_run_stopped_by_a_failed_snapshot(self) -> None:
        self.three(sidecar=_OTHER)
        before = self._snapshot()
        with self.failing_saves("after"):
            self.assertIsNotNone(self._apply(_CANDIDATE).record_error)
        self.assertFalse(self.undo().has_errors)
        self.assertEqual(self._snapshot(), before)
        self.assert_nothing_recorded()

    def test_a_sidecar_really_rewritten_is_recorded(self) -> None:
        self._mp3("01.mp3", [(3, _JPEG, _OLD, "")])
        (self.album / "folder.jpg").write_bytes(_OTHER)
        self.assertFalse(self._apply(ApplyOptions(cover=ta_plan.COMMON)).has_errors)
        self.assertFalse(self.undo().has_errors)
        self.assert_pictures(_OLD, _OTHER)

    def test_tracks_put_back_by_hand_after_a_killed_undo(self) -> None:
        self.three()
        before = self._snapshot()
        self.assertFalse(self._apply(_CANDIDATE).has_errors)
        with (
            mock.patch.object(ta_undo, "_undo_tracks", side_effect=SystemExit),
            self.assertRaises(SystemExit),
        ):
            self.undo()
        self.put(before)
        (self.album / "folder.jpg").unlink()
        self.assertFalse(self.undo().has_errors)
        self.assertIsNone(self.manifest().undo_media)


class HalfUndoneTest(CutCase):
    """An undo finishing another records only what it can still prove."""

    def test_a_first_undo_that_could_not_save_its_picture(self) -> None:
        self.three()
        self.assertFalse(self._apply(_CANDIDATE).has_errors)
        with self.failing_saves("before-undo"):
            written = self.undo_holding("03.mp3")
        self.put(written)
        self.assertFalse(self.undo().has_errors)
        self.assert_pictures(_NEW, _OLD)

    def test_a_first_undo_by_the_code_before_snapshots(self) -> None:
        self.three()
        self.assertFalse(self._apply(_CANDIDATE).has_errors)
        written = self.undo_holding("03.mp3")
        self.forget_media()
        self.put(written)
        self.assertFalse(self.undo().has_errors)
        self.assert_pictures(_NEW, _OLD)

    def test_neither_route_records_a_cover_it_cannot_prove(self) -> None:
        for route in ("unsaved", "old code"):
            with self.subTest(route):
                self.setUp()
                self.three()
                before = self._snapshot()
                self.assertFalse(self._apply(_CANDIDATE).has_errors)
                if route == "unsaved":
                    with self.failing_saves("before-undo"):
                        self.undo_holding("03.mp3")
                else:
                    self.undo_holding("03.mp3")
                    self.forget_media()
                self.put({"03.mp3": before["03.mp3"]})  # by hand, not by the undo
                self.assertFalse(self.undo().has_errors)
                self.assert_nothing_recorded()

    def test_a_kept_picture_with_two_possible_covers_put_back(self) -> None:
        # The first undo put the sidecar back, or found it untouched: no longer known.
        self.three(sidecar=_OTHER)
        self.assertFalse(self._apply(_CANDIDATE).has_errors)
        written = self.undo_holding("03.mp3")
        self.assertEqual(self.saved("before-undo.jpg"), _NEW)
        self.put(written)
        self.assertFalse(self.undo().has_errors)
        self.assertIsNone(self.manifest().undo_media)

    def test_a_restored_track_edited_since_is_not_what_the_undo_put_back(self) -> None:
        self.three()
        self.assertFalse(self._apply(_CANDIDATE).has_errors)
        written = self.undo_holding("03.mp3")
        for name in ("01.mp3", "02.mp3"):
            self._mp3(name, [(3, _JPEG, _OTHER, "")])
        self.put(written)
        self.assertFalse(self.undo().has_errors)
        self.assert_pictures(_NEW, _OLD)

    def test_an_old_run_on_bare_tracks_beside_its_cover_is_unknown(self) -> None:
        self._mp3("01.mp3", [])
        (self.album / "folder.jpg").write_bytes(_NEW)
        self._propose(_NEW)
        self.assertFalse(self._apply(_CANDIDATE).has_errors)
        self.forget_media()
        self.assertFalse(self.undo().has_errors)
        self.assertIsNone(self.manifest().undo_media)


class LinkedPictureTest(CutCase):
    """A link under a picture's name is never taken for a kept picture."""

    def test_a_linked_before_undo_is_replaced_not_kept(self) -> None:
        self.three()
        self.assertFalse(self._apply(_CANDIDATE).has_errors)
        outside = Path(self._tmp.name) / "outside.jpg"
        outside.write_bytes(_OTHER)
        kept = self.one_run() / "before-undo.jpg"
        _symlink_or_skip(self, kept, outside)
        self.assertFalse(self.undo().has_errors)
        self.assertFalse(kept.is_symlink())
        self.assert_pictures(_NEW, _OLD)
        self.assertEqual(outside.read_bytes(), _OTHER)
