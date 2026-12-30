"""apply keeps a matching sidecar in step, and clears spent previews on success."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import run_lock  # noqa: E402 - on sys.path through ta_located
import ta_apply  # noqa: E402 - import follows the src sys.path bootstrap
import ta_embed  # noqa: E402 - import follows the src sys.path bootstrap
import ta_read  # noqa: E402 - import follows the src sys.path bootstrap
import ta_scan  # noqa: E402 - import follows the src sys.path bootstrap
import ta_undo  # noqa: E402 - import follows the src sys.path bootstrap
from apply_case import _RULES, _Base  # noqa: E402 - beside this module
from ta_layout import previews_dir  # noqa: E402 - import follows the src sys.path bootstrap
from ta_plan import ApplyOptions  # noqa: E402 - import follows the src sys.path bootstrap
from ta_rules import ArtRules, FixCategory  # noqa: E402 - import follows the src path
from ta_scan import ArtCheck  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import CropKind  # noqa: E402 - import follows the src sys.path bootstrap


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


class SidecarFollowsTest(_Base):
    """A strip that rewrites the embedded cover rewrites a sidecar that matched it."""

    def _matching(self, name: str) -> bytes:
        cover = af.png_bytes(32, 32, text="scan")
        for track in ("01.mp3", "02.mp3"):
            self._mp3(track, [(3, "image/png", cover, "")])
        (self.album / name).write_bytes(cover)
        return cover

    def _scan(self) -> ta_scan.AlbumScan:
        art = ta_read.read_album(self.album, _RULES.sidecar_name)
        return ta_scan.scan_art(art, _RULES)

    def test_a_matching_sidecar_gets_the_stripped_bytes_and_undo_restores_it(
        self,
    ) -> None:
        self._matching("Folder.png")
        before = self._snapshot()
        report = self._apply()
        self.assertFalse(report.has_errors)
        stripped = ta_embed.read_pictures(self.album / "01.mp3")[0][3]
        self.assertEqual((self.album / "Folder.png").read_bytes(), stripped)
        self.assertEqual([e.name for e in report.sidecars], ["Folder.png"])
        self.assertFalse(self._scan().has(ArtCheck.SIDECAR_DIFFERS))
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(undo.has_errors)
        self.assertEqual(self._snapshot(), before)

    def test_a_sidecar_that_differed_before_is_left_as_is(self) -> None:
        self._matching("folder.png")
        other = af.png_bytes(16, 16)
        (self.album / "folder.png").write_bytes(other)
        report = self._apply()
        self.assertEqual(report.sidecars, ())
        self.assertEqual((self.album / "folder.png").read_bytes(), other)

    def test_no_strip_means_no_rewrite(self) -> None:
        cover = self._matching("folder.png")
        rules = ArtRules(min_px=16, fix=frozenset({FixCategory.WRITE_SIDECAR}))
        report = self._apply_with(rules)
        self.assertIsNone(report.run_id)
        self.assertEqual((self.album / "folder.png").read_bytes(), cover)

    def test_two_sidecars_are_left_for_the_owner(self) -> None:
        cover = self._matching("folder.png")
        (self.album / "folder.jpg").write_bytes(af.jpeg_bytes(16, 16))
        report = self._apply()
        self.assertEqual(report.sidecars, ())
        self.assertEqual((self.album / "folder.png").read_bytes(), cover)

    def _apply_with(self, rules: ArtRules) -> ta_apply.ArtApplyReport:
        return ta_apply.apply_album_art(
            self.album, rules, ApplyOptions(), self.wiring, dry_run=False
        )


class UndoCutShortTest(_Base):
    """A track undo cut short leaves the sidecars for the retry, untouched."""

    def test_sidecars_wait_when_the_track_undo_stops(self) -> None:
        cover = af.png_bytes(32, 32, text="scan")
        self._mp3("01.mp3", [(3, "image/png", cover, "")])
        self._apply()
        written = (self.album / "folder.png").read_bytes()
        for cut in ({"record_error": "no space"}, {"interrupted": True}):
            stopped = ta_undo.UndoReport("run", True, (), **cut)  # type: ignore[arg-type]
            with (
                self.subTest(cut=cut),
                mock.patch.object(ta_undo.ts_undo, "undo_run", return_value=stopped),
            ):
                undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
                self.assertTrue(undo.has_errors)
                self.assertEqual(undo.sidecars, ta_undo.SidecarUndo((), ()))
                self.assertEqual((self.album / "folder.png").read_bytes(), written)
        undo = ta_undo.undo_album_art(self.album, None, run_lock.acquire)
        self.assertFalse(undo.has_errors)
        self.assertFalse((self.album / "folder.png").exists())


class PreviewsSpentTest(_Base):
    """The previews of a refused apply are spent once an apply succeeds."""

    def _refuse(self) -> Path:
        self._mp3("01.mp3", [(3, "image/jpeg", af.jpeg_bytes(30, 20), "")])
        refused = self._apply(ApplyOptions(square=True))
        self.assertIsNotNone(refused.plan.refusal)
        folder = previews_dir(self.album)
        self.assertTrue(any(folder.iterdir()))
        return folder

    def test_a_refused_apply_keeps_them(self) -> None:
        folder = self._refuse()
        self._apply(ApplyOptions(square=True))
        self.assertTrue(any(folder.iterdir()))

    def test_a_successful_apply_removes_them(self) -> None:
        folder = self._refuse()
        report = self._apply(ApplyOptions(square=True, crop=CropKind.CENTER))
        self.assertFalse(report.has_errors)
        self.assertIsNotNone(report.run_id)
        self.assertFalse(folder.exists())

    def test_a_folder_of_the_owners_inside_them_is_kept(self) -> None:
        folder = self._refuse()
        (folder / "mine").mkdir()
        self._apply(ApplyOptions(square=True, crop=CropKind.CENTER))
        self.assertEqual([p.name for p in folder.iterdir()], ["mine"])

    def test_an_apply_with_errors_keeps_them(self) -> None:
        folder = self._refuse()
        failing = mock.patch.object(
            ta_apply.ta_embed, "embed_track", side_effect=OSError("denied")
        )
        with failing:
            report = self._apply(ApplyOptions(square=True, crop=CropKind.CENTER))
        self.assertTrue(report.has_errors)
        self.assertTrue(any(folder.iterdir()))


class DropPreviewsTest(_Base):
    """`_drop_previews` never follows a link and never fails the run."""

    def test_a_linked_previews_folder_and_a_linked_entry_are_left(self) -> None:
        outside = self.album.parent / "outside"
        outside.mkdir()
        (outside / "keep.jpg").write_bytes(b"x")
        folder = previews_dir(self.album)
        folder.parent.mkdir()
        _symlink_or_skip(self, folder, outside, target_is_directory=True)
        ta_apply._drop_previews(self.album)
        self.assertTrue((outside / "keep.jpg").exists())
        folder.unlink()
        folder.mkdir()
        _symlink_or_skip(self, folder / "link.jpg", outside / "keep.jpg")
        ta_apply._drop_previews(self.album)
        self.assertTrue((folder / "link.jpg").is_symlink())

    def test_a_failed_removal_is_left_quietly(self) -> None:
        folder = previews_dir(self.album)
        folder.mkdir(parents=True)
        (folder / "proposal-center.jpg").write_bytes(b"x")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("held")):
            ta_apply._drop_previews(self.album)
        self.assertTrue((folder / "proposal-center.jpg").exists())


if __name__ == "__main__":
    unittest.main()
