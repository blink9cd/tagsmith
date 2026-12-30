"""Tests for off-square `--cover <file>` preview continuity and `--cover preview`."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent), str(_HERE.parent / "src"), str(_HERE)]

import art  # noqa: E402 - import follows the sys.path bootstrap
import art_cli_case  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - beside this module
import ta_embed  # noqa: E402 - import follows the src sys.path bootstrap
import ta_image  # noqa: E402 - import follows the src sys.path bootstrap
import ta_plan  # noqa: E402 - import follows the src sys.path bootstrap
import ta_scan  # noqa: E402 - import follows the src sys.path bootstrap
from ta_layout import previews_dir  # noqa: E402 - import follows the src sys.path bootstrap
from ta_plan import ApplyOptions  # noqa: E402 - import follows the src sys.path bootstrap
from ta_rules import ArtRules  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import (  # noqa: E402 - import follows the src sys.path bootstrap
    IMAGE_LIMIT_BYTES,
    AlbumArt,
    AlbumTags,
    CropKind,
    ImageFormat,
    Picture,
    TrackArt,
)

_RULES = ArtRules(min_px=16, max_px=200)
_PROG = "art"
_CANNOT_RUN = 2


def _scan(album: Path, *tracks: tuple[Picture, ...]) -> ta_scan.AlbumScan:
    rows = tuple(TrackArt(f"{i:02}.mp3", p) for i, p in enumerate(tracks, 1))
    art_album = AlbumArt(
        album, rows, (), AlbumTags("Band", "Record", None, len(rows)), ()
    )
    return ta_scan.scan_art(art_album, _RULES)


def _front(data: bytes, mime: str = "image/jpeg") -> Picture:
    return Picture(3, mime, "", data)


def _no_run(_argv: object, _stdin: bytes, _timeout: float) -> bytes:
    raise AssertionError("jpegtran is not needed by these cases")


def _plan(scan: ta_scan.AlbumScan, options: ApplyOptions) -> ta_plan.ApplyPlan:
    return ta_plan.plan_apply(
        scan, _RULES, options, proposal=None, run=_no_run, which=lambda _n: None
    )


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


class PreviewCoverPlanTest(unittest.TestCase):
    """Plan-level behavior for `--cover <file>` big mismatch and `--cover preview`."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.album = self.root / "Album"
        self.album.mkdir()

    def _scan_one(self) -> ta_scan.AlbumScan:
        return _scan(self.album, (_front(af.jpeg_bytes(20, 20)),))

    def test_preview_constant_is_preview(self) -> None:
        self.assertEqual(ta_plan.PREVIEW, "preview")

    def test_wide_jpeg_file_refuses_with_previews_and_source(self) -> None:
        wide = af.jpeg_bytes(30, 20)
        image = self.root / "wide.jpg"
        image.write_bytes(wide)
        plan = _plan(self._scan_one(), ApplyOptions(cover=str(image)))
        self.assertIn("--crop", plan.refusal or "")
        self.assertEqual(
            sorted(plan.previews), ["proposal-center.jpg", "proposal-split.jpg"]
        )
        self.assertEqual(plan.preview_source, ("source.jpg", wide))
        self.assertEqual(
            sorted(plan.preview_files),
            ["proposal-center.jpg", "proposal-split.jpg", "source.jpg"],
        )

    def test_wide_png_file_refuses_with_png_previews_and_source(self) -> None:
        wide = af.png_bytes(30, 20)
        image = self.root / "wide.png"
        image.write_bytes(wide)
        plan = _plan(self._scan_one(), ApplyOptions(cover=str(image)))
        self.assertIn("--crop", plan.refusal or "")
        self.assertEqual(
            sorted(plan.previews), ["proposal-center.png", "proposal-split.png"]
        )
        self.assertEqual(plan.preview_source, ("source.png", wide))

    def test_slightly_off_square_file_crops_cleanly_without_square_flag(self) -> None:
        near = af.jpeg_bytes(100, 99)
        image = self.root / "near.jpg"
        image.write_bytes(near)
        plan = _plan(self._scan_one(), ApplyOptions(cover=str(image)))
        self.assertIsNone(plan.refusal)
        self.assertEqual(dict(plan.previews), {})
        info = ta_image.probe(plan.writes[0].pictures[0].data)
        self.assertEqual((info.width, info.height), (99, 99))

    def test_preview_crop_center_renders_from_saved_jpeg_source(self) -> None:
        folder = previews_dir(self.album)
        folder.mkdir(parents=True)
        (folder / "source.jpg").write_bytes(af.jpeg_bytes(30, 20))
        plan = _plan(
            self._scan_one(),
            ApplyOptions(cover=ta_plan.PREVIEW, crop=CropKind.CENTER),
        )
        self.assertIsNone(plan.refusal)
        info = ta_image.probe(plan.writes[0].pictures[0].data)
        self.assertEqual((info.width, info.height), (20, 20))
        self.assertIs(info.format, ImageFormat.JPEG)

    def test_preview_crop_split_renders_from_saved_png_source(self) -> None:
        folder = previews_dir(self.album)
        folder.mkdir(parents=True)
        (folder / "source.png").write_bytes(af.png_bytes(30, 20))
        plan = _plan(
            self._scan_one(),
            ApplyOptions(cover=ta_plan.PREVIEW, crop=CropKind.SPLIT),
        )
        self.assertIsNone(plan.refusal)
        info = ta_image.probe(plan.writes[0].pictures[0].data)
        self.assertEqual((info.width, info.height), (25, 25))
        self.assertIs(info.format, ImageFormat.PNG)

    def test_preview_without_crop_refuses_and_keeps_source(self) -> None:
        wide = af.jpeg_bytes(30, 20)
        folder = previews_dir(self.album)
        folder.mkdir(parents=True)
        (folder / "source.jpg").write_bytes(wide)
        plan = _plan(self._scan_one(), ApplyOptions(cover=ta_plan.PREVIEW))
        self.assertIn("--crop", plan.refusal or "")
        self.assertEqual(plan.preview_source, ("source.jpg", wide))

    def test_preview_missing_source_refuses_cleanly(self) -> None:
        plan = _plan(
            self._scan_one(),
            ApplyOptions(cover=ta_plan.PREVIEW, crop=CropKind.CENTER),
        )
        self.assertIn("no saved preview", plan.refusal or "")

    def test_preview_linked_folder_refuses_cleanly(self) -> None:
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "source.jpg").write_bytes(af.jpeg_bytes(30, 20))
        folder = previews_dir(self.album)
        folder.parent.mkdir(parents=True)
        os.symlink(outside, folder)
        plan = _plan(
            self._scan_one(),
            ApplyOptions(cover=ta_plan.PREVIEW, crop=CropKind.CENTER),
        )
        self.assertIn("link", plan.refusal or "")

    def test_preview_symlinked_source_file_refuses_cleanly(self) -> None:
        outside = self.root / "outside.jpg"
        outside.write_bytes(af.jpeg_bytes(30, 20))
        folder = previews_dir(self.album)
        folder.mkdir(parents=True)
        os.symlink(outside, folder / "source.jpg")
        plan = _plan(
            self._scan_one(),
            ApplyOptions(cover=ta_plan.PREVIEW, crop=CropKind.CENTER),
        )
        self.assertIn("cannot read preview source.jpg", plan.refusal or "")

    def test_preview_oversized_source_refuses_cleanly(self) -> None:
        folder = previews_dir(self.album)
        folder.mkdir(parents=True)
        (folder / "source.jpg").write_bytes(
            b"\xff\xd8\xff" + b"\x00" * IMAGE_LIMIT_BYTES
        )
        plan = _plan(
            self._scan_one(),
            ApplyOptions(cover=ta_plan.PREVIEW, crop=CropKind.CENTER),
        )
        self.assertIn(f"over {IMAGE_LIMIT_BYTES} bytes", plan.refusal or "")

    def test_preview_corrupt_source_refuses_cleanly(self) -> None:
        folder = previews_dir(self.album)
        folder.mkdir(parents=True)
        (folder / "source.jpg").write_bytes(b"not an image")
        plan = _plan(
            self._scan_one(),
            ApplyOptions(cover=ta_plan.PREVIEW, crop=CropKind.CENTER),
        )
        self.assertIn("not a JPEG or PNG", plan.refusal or "")


class PreviewCoverCliTest(art_cli_case.CliCase):
    """End-to-end CLI flow: choose wide cover -> previews + source -> apply preview."""

    def run_named(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = art.main(
                ["--album", str(self.album), *argv], wiring=self.wiring(), prog=_PROG
            )
        return code, out.getvalue(), err.getvalue()

    @staticmethod
    def counts(out: str) -> str:
        return next(
            line
            for line in out.splitlines()
            if line.startswith(("changed ", "would change "))
        )

    def test_wide_jpeg_refusal_then_preview_center_round_trip(self) -> None:
        wide = af.jpeg_bytes(30, 20)
        chosen = self.album.parent / "chosen.jpg"
        chosen.write_bytes(wide)
        code, out, err = self.run_named(
            "--mode", "apply", "--cover", str(chosen), "--progress-lines"
        )
        self.assertEqual(code, _CANNOT_RUN)
        self.assertIn("refused:", err)
        self.assertEqual(
            self.counts(out),
            "changed 0 · unchanged 0 · errors 0 · undo tags 0 · undo art 0 · previews 1",
        )
        folder = previews_dir(self.album)
        self.assertEqual(
            sorted(p.name for p in folder.iterdir()),
            ["proposal-center.jpg", "proposal-split.jpg", "source.jpg"],
        )
        self.assertEqual((folder / "source.jpg").read_bytes(), wide)

        # Even if the original chosen file is removed, `--cover preview` works.
        chosen.unlink()
        code, out, err = self.run_named(
            "--mode",
            "apply",
            "--cover",
            "preview",
            "--crop",
            "center",
            "--progress-lines",
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(
            self.counts(out),
            "changed 1 · unchanged 0 · errors 0 · undo tags 0 · undo art 1",
        )
        self.assertFalse(folder.exists())
        embedded = ta_embed.read_pictures(self.album / "01.mp3")[0][3]
        info = ta_image.probe(embedded)
        self.assertEqual((info.width, info.height), (20, 20))
        self.assertEqual((self.album / "folder.jpg").read_bytes(), embedded)

    def test_wide_png_refusal_then_preview_split_round_trip(self) -> None:
        wide = af.png_bytes(30, 20)
        chosen = self.album.parent / "chosen.png"
        chosen.write_bytes(wide)
        code, out, _err = self.run_named(
            "--mode", "apply", "--cover", str(chosen), "--progress-lines"
        )
        self.assertEqual(code, _CANNOT_RUN)
        self.assertIn("· previews 1", self.counts(out))
        folder = previews_dir(self.album)
        self.assertEqual(
            sorted(p.name for p in folder.iterdir()),
            ["proposal-center.png", "proposal-split.png", "source.png"],
        )
        code, out, err = self.run_named(
            "--mode",
            "apply",
            "--cover",
            "preview",
            "--crop",
            "split",
            "--progress-lines",
        )
        self.assertEqual(code, 0, err)
        self.assertNotIn("previews", self.counts(out))
        self.assertFalse(folder.exists())
        embedded = ta_embed.read_pictures(self.album / "01.mp3")[0][3]
        info = ta_image.probe(embedded)
        self.assertEqual((info.width, info.height), (25, 25))
        self.assertIs(info.format, ImageFormat.PNG)
        self.assertEqual((self.album / "folder.png").read_bytes(), embedded)

    def test_dry_run_wide_cover_writes_no_previews_and_no_previews_suffix(self) -> None:
        chosen = self.album.parent / "wide.jpg"
        chosen.write_bytes(af.jpeg_bytes(30, 20))
        code, out, _err = self.run_named(
            "--mode", "apply", "--cover", str(chosen), "--dry-run", "--progress-lines"
        )
        self.assertEqual(code, _CANNOT_RUN)
        self.assertFalse(previews_dir(self.album).exists())
        self.assertEqual(
            self.counts(out),
            "would change 0 · unchanged 0 · errors 0 · undo tags 0 · undo art 0",
        )

    def test_preview_without_saved_source_exits_2_without_previews_suffix(self) -> None:
        code, out, err = self.run_named(
            "--mode", "apply", "--cover", "preview", "--progress-lines"
        )
        self.assertEqual(code, _CANNOT_RUN)
        self.assertIn("no saved preview", err)
        self.assertEqual(
            self.counts(out),
            "changed 0 · unchanged 0 · errors 0 · undo tags 0 · undo art 0",
        )

    def test_preview_without_crop_preserves_source_and_emits_previews_1(self) -> None:
        wide = af.jpeg_bytes(30, 20)
        folder = previews_dir(self.album)
        folder.mkdir(parents=True)
        (folder / "source.jpg").write_bytes(wide)
        code, out, err = self.run_named(
            "--mode", "apply", "--cover", "preview", "--progress-lines"
        )
        self.assertEqual(code, _CANNOT_RUN)
        self.assertIn("--crop", err)
        self.assertEqual((folder / "source.jpg").read_bytes(), wide)
        self.assertEqual(
            self.counts(out),
            "changed 0 · unchanged 0 · errors 0 · undo tags 0 · undo art 0 · previews 1",
        )

    def test_dry_run_preview_refuses_symlinked_art_run_folder(self) -> None:
        outside = Path(tempfile.mkdtemp())
        self.addCleanup(
            lambda: __import__("shutil").rmtree(outside, ignore_errors=True)
        )
        ext_previews = outside / ".previews"
        ext_previews.mkdir()
        (ext_previews / "source.jpg").write_bytes(af.jpeg_bytes(30, 20))
        _symlink_or_skip(self, self.album / ".tagsmith-art", outside)

        code, _out, err = self.run_named(
            "--mode", "apply", "--cover", "preview", "--crop", "center", "--dry-run"
        )
        self.assertEqual(code, _CANNOT_RUN)
        self.assertIn("link", err)


if __name__ == "__main__":
    unittest.main()
