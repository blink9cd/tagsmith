"""Undo when the album's own cover differs from the run's name only in letter case.

On a case-insensitive folder ``folder.jpg`` opens the owner's ``Folder.jpg``. These
albums must end byte for byte, and name for name, as they were on either kind of
folder; `RunNeverWroteTest` pins the rule itself where the folder is case-sensitive.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import ta_apply  # noqa: E402 - import follows the src sys.path bootstrap
import ta_sidecar as sc  # noqa: E402 - import follows the src sys.path bootstrap
from test_ta_media_changes import _CANDIDATE, _JPEG  # noqa: E402 - beside this module
from test_ta_media_undo import _NEW, _OLD, UndoCase  # noqa: E402 - beside this module

_EDITED: Final = b"edited by hand"


class CaseVariantUndoTest(UndoCase):
    """An album whose cover file is ``Folder.jpg``, undone through the real undo."""

    def _album(self, cover: bytes) -> dict[str, bytes]:
        """Build the album with a proposed new cover; return its files as they are."""
        self._mp3("01.mp3", [(3, _JPEG, _OLD, "")])
        (self.album / "Folder.jpg").write_bytes(cover)
        before = self._snapshot()
        self._propose(_NEW)
        return before

    def _apply_without_the_cover_file(self) -> ta_apply.ArtApplyReport:
        """Apply, failing after the tracks and before the cover-file step."""
        failing = mock.patch.object(sc, "write_sidecars", side_effect=OSError("full"))
        with failing:
            report = self._apply(_CANDIDATE)
        self.assertIsNotNone(report.sidecar_error)
        return report

    def _assert_undone(self, before: dict[str, bytes]) -> None:
        """Undo twice: both are clean, and the album is as it was after each."""
        for _attempt in range(2):
            self.assertFalse(self.undo().has_errors)
            self.assertEqual(self._snapshot(), before)
        self.assertTrue(all(e.undone for e in sc.read_record(self.one_run())))

    def test_a_run_that_never_wrote_its_cover_file_undoes_whole(self) -> None:
        before = self._album(_OLD)
        self._apply_without_the_cover_file()
        self._assert_undone(before)

    def test_an_original_holding_the_runs_bytes_is_never_removed(self) -> None:
        (self.album / "folder.png").write_bytes(_OLD)  # else no cover file is planned
        before = self._album(_NEW)
        self._apply_without_the_cover_file()
        # Without its backup, an original once removed could not be put back.
        (self.one_run() / "sidecar" / "Folder.jpg").unlink()
        self._assert_undone(before)

    def test_an_original_renamed_to_a_third_spelling_is_left_alone(self) -> None:
        self._album(_OLD)
        self._apply_without_the_cover_file()
        renamed = self.album / "FOLDER.jpg"
        (self.album / "Folder.jpg").rename(renamed)
        self.assertFalse(self.undo().has_errors)
        self.assertEqual(renamed.read_bytes(), _OLD)

    def test_a_renamed_original_holding_the_runs_bytes_is_never_removed(self) -> None:
        (self.album / "folder.png").write_bytes(_OLD)  # else no cover file is planned
        self._album(_NEW)
        self._apply_without_the_cover_file()
        (self.one_run() / "sidecar" / "Folder.jpg").unlink()
        renamed = self.album / "FOLDER.jpg"
        (self.album / "Folder.jpg").rename(renamed)
        self.undo()  # a case-sensitive folder misses Folder.jpg and its backup
        self.assertEqual(renamed.read_bytes(), _NEW)

    def test_undo_never_says_it_removed_a_file_the_run_did_not_write(self) -> None:
        self._album(_OLD)
        self._apply_without_the_cover_file()
        self.assertEqual(self.undo().sidecars.notes, ("Folder.jpg: restored",))

    def test_an_undo_cut_before_its_record_finishes_on_the_next(self) -> None:
        before = self._album(_OLD)
        self.assertFalse(self._apply(_CANDIDATE).has_errors)
        with (
            mock.patch.object(sc, "write_record", side_effect=OSError("cut")),
            self.assertRaises(OSError),
        ):
            self.undo()
        self._assert_undone(before)

    def test_an_album_left_stuck_by_an_earlier_undo_finishes(self) -> None:
        before = self._album(_OLD)
        self._apply_without_the_cover_file()
        run_dir = self.one_run()
        # What the undo before this fix recorded: the original done, the new name not.
        stuck = [
            sc.SidecarEntry(
                e.name, e.existed, e.sha256_before, e.backup, e.sha256_after, e.existed
            )
            for e in sc.read_record(run_dir)
        ]
        sc.write_record(run_dir, stuck)
        self._assert_undone(before)

    def test_an_original_edited_by_hand_is_refused_until_put_back(self) -> None:
        before = self._album(_OLD)
        self._apply_without_the_cover_file()
        cover = self.album / "Folder.jpg"
        cover.write_bytes(_EDITED)
        self.assertTrue(self.undo().sidecars.errors)
        self.assertEqual(cover.read_bytes(), _EDITED)
        cover.write_bytes(_OLD)
        self._assert_undone(before)


class RunNeverWroteTest(unittest.TestCase):
    """The rule itself, on listings given by hand, so any folder kind tests it."""

    _MINE: Final = sc.SidecarEntry("Folder.jpg", True, "old", "sidecar/Folder.jpg")
    _PLANNED: Final = sc.SidecarEntry("folder.jpg", False, None, None, "new")

    def _never_wrote(
        self,
        on_disk: set[str],
        sha: str,
        *,
        entry: sc.SidecarEntry = _PLANNED,
        others: tuple[sc.SidecarEntry, ...] = (_MINE,),
    ) -> bool:
        return sc.is_original_by_another_case(entry, sha, (*others, entry), on_disk)

    def test_the_original_under_its_own_spelling_is_not_the_runs(self) -> None:
        self.assertTrue(self._never_wrote({"Folder.jpg"}, "old"))

    def test_a_file_spelled_as_the_run_wrote_it_is_the_runs(self) -> None:
        self.assertFalse(self._never_wrote({"folder.jpg"}, "old"))
        self.assertFalse(self._never_wrote({"folder.jpg", "Folder.jpg"}, "old"))

    def test_other_bytes_under_the_originals_name_are_not_the_original(self) -> None:
        self.assertFalse(self._never_wrote({"Folder.jpg"}, "new"))

    def test_an_entry_that_existed_is_never_taken_for_another(self) -> None:
        mine = sc.SidecarEntry("FOLDER.jpg", True, "x", "sidecar/FOLDER.jpg")
        self.assertFalse(self._never_wrote({"Folder.jpg"}, "old", entry=mine))

    def test_only_a_recorded_original_of_the_same_name_counts(self) -> None:
        absent = sc.SidecarEntry("Folder.jpg", False, None, None)
        other = sc.SidecarEntry("Folder.png", True, "old", "sidecar/Folder.png")
        self.assertFalse(self._never_wrote({"Folder.jpg"}, "old", others=(absent,)))
        self.assertFalse(self._never_wrote({"FOLDER.jpg"}, "old", others=(other,)))

    def test_the_original_under_a_third_spelling_is_not_the_runs(self) -> None:
        self.assertTrue(self._never_wrote({"FOLDER.jpg"}, "old"))


if __name__ == "__main__":
    unittest.main()
