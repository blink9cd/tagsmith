"""Tests for the lossless strip: PNG chunks in-process, JPEG through jpegtran."""

from __future__ import annotations

import os
import shutil
import sys
import unittest
from collections.abc import Sequence
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_image  # noqa: E402 - import follows the src sys.path bootstrap
import ta_strip  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import (  # noqa: E402
    ArtError,
    ImageFormat,
    RunTool,
    StripRefusedError,
    StripUnavailableError,
)


def _returning(data: bytes) -> RunTool:
    """A fake jpegtran that ignores its call and answers *data*."""

    def run(_argv: Sequence[str], _stdin: bytes, _timeout: float) -> bytes:
        return data

    return run


def _never_run(_argv: Sequence[str], _stdin: bytes, _timeout: float) -> bytes:
    raise AssertionError("jpegtran must not run")


class PngStripTest(unittest.TestCase):
    def test_text_chunks_go_and_pixels_and_icc_stay(self) -> None:
        source = af.png_bytes(8, 8, text="scanned", icc=True)
        out = ta_strip.strip_picture(
            source, ImageFormat.PNG, run=_never_run, which=lambda _n: None
        )
        info = ta_image.probe(out)
        self.assertFalse(info.has_metadata)
        self.assertTrue(info.has_icc)
        self.assertTrue(ta_image.same_pixels(source, out))


class OrientationTest(unittest.TestCase):
    def test_a_rotated_jpeg_is_refused_without_running_jpegtran(self) -> None:
        with self.assertRaises(StripRefusedError) as caught:
            ta_strip.strip_jpeg(
                af.jpeg_bytes(8, 8, orientation=6),
                run=_never_run,
                which=lambda _n: "/x",
            )
        self.assertIn("orientation", str(caught.exception))

    def test_a_rotated_png_is_refused(self) -> None:
        with self.assertRaises(StripRefusedError) as caught:
            ta_strip.strip_png(af.png_bytes(8, 8, orientation=6))
        self.assertIn("orientation 6", str(caught.exception))

    def test_a_malformed_orientation_is_refused_not_a_crash(self) -> None:
        for value in (0, 9, "x"):
            with self.subTest(value=value), self.assertRaises(StripRefusedError):
                ta_strip.strip_jpeg(
                    af.jpeg_bytes(8, 8, orientation=value),
                    run=_never_run,
                    which=lambda _n: "/x",
                )

    def test_an_upright_orientation_tag_is_stripped(self) -> None:
        source = af.jpeg_bytes(8, 8, orientation=1)
        out = ta_strip.strip_jpeg(
            source, run=_returning(af.jpeg_bytes(8, 8)), which=lambda _n: "/x"
        )
        self.assertFalse(ta_image.probe(out).has_metadata)


class ErrorTypesTest(unittest.TestCase):
    def test_missing_and_refused_are_distinct(self) -> None:
        self.assertTrue(issubclass(StripUnavailableError, ArtError))
        self.assertTrue(issubclass(StripRefusedError, ArtError))
        self.assertFalse(issubclass(StripUnavailableError, StripRefusedError))
        self.assertFalse(issubclass(StripRefusedError, StripUnavailableError))


class JpegStripTest(unittest.TestCase):
    def test_missing_jpegtran_is_unavailable_and_names_the_installer(self) -> None:
        with self.assertRaises(StripUnavailableError) as caught:
            ta_strip.strip_jpeg(
                af.jpeg_bytes(8, 8, exif=True), run=_never_run, which=lambda _n: None
            )
        self.assertIn("libjpeg-turbo", str(caught.exception))

    def test_output_with_other_pixels_is_refused(self) -> None:
        other = af.jpeg_bytes(8, 8, color=(0, 0, 255))
        with self.assertRaises(StripRefusedError):
            ta_strip.strip_jpeg(
                af.jpeg_bytes(8, 8, exif=True),
                run=lambda _a, _s, _t: other,
                which=lambda _n: "/fake/jpegtran",
            )

    def test_output_still_carrying_metadata_or_losing_icc_is_refused(self) -> None:
        source = af.jpeg_bytes(8, 8, exif=True, icc=True)
        for bad in (source, af.jpeg_bytes(8, 8)):
            with self.subTest(bad=len(bad)), self.assertRaises(StripRefusedError):
                ta_strip.strip_jpeg(source, run=_returning(bad), which=lambda _n: "/x")

    def test_unreadable_output_is_refused(self) -> None:
        with self.assertRaises(StripRefusedError):
            ta_strip.strip_jpeg(
                af.jpeg_bytes(8, 8, exif=True),
                run=lambda _a, _s, _t: b"",
                which=lambda _n: "/x",
            )

    def test_jpegtran_is_given_copy_icc_and_reads_stdin(self) -> None:
        seen: list[list[str]] = []
        source = af.jpeg_bytes(8, 8, comment=b"scan")
        clean = af.jpeg_bytes(8, 8)

        def record(argv: Sequence[str], stdin: bytes, timeout: float) -> bytes:
            seen.append(list(argv))
            self.assertEqual((stdin, timeout), (source, ta_strip.STRIP_TIMEOUT_S))
            return clean

        ta_strip.strip_jpeg(source, run=record, which=lambda _n: "/x/jpegtran")
        self.assertEqual(seen, [["/x/jpegtran", "-copy", "icc"]])

    def test_strip_picture_routes_jpeg_to_jpegtran(self) -> None:
        source = af.jpeg_bytes(8, 8, comment=b"scan")
        out = ta_strip.strip_picture(
            source,
            ImageFormat.JPEG,
            run=lambda _a, _s, _t: af.jpeg_bytes(8, 8),
            which=lambda _n: "/x",
        )
        self.assertFalse(ta_image.probe(out).has_metadata)


class RealRunTest(unittest.TestCase):
    """The run seam's failure mapping, using the running interpreter as the tool."""

    def test_success_returns_stdout(self) -> None:
        out = ta_strip.real_run(
            [
                sys.executable,
                "-c",
                "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())",
            ],
            b"abc",
            30.0,
        )
        self.assertEqual(out, b"abc")

    def test_failure_timeout_and_missing_program_are_refusals(self) -> None:
        cases = {
            "exit": ([sys.executable, "-c", "raise SystemExit(3)"], 30.0),
            "timeout": ([sys.executable, "-c", "import time; time.sleep(30)"], 0.2),
            "missing": ([str(_HERE / "no-such-program")], 30.0),
        }
        for words, (argv, timeout) in cases.items():
            with self.subTest(words=words), self.assertRaises(StripRefusedError):
                ta_strip.real_run(argv, b"", timeout)

    def test_empty_output_is_a_refusal(self) -> None:
        with self.assertRaises(StripRefusedError):
            ta_strip.real_run([sys.executable, "-c", "pass"], b"", 30.0)

    def test_art_defensive_branches(self) -> None:
        import json
        import tempfile
        from unittest import mock
        import ta_proposal
        import ta_sidecar
        import ta_square
        from ta_types import (
            ArtError,
            CropKind,
            ImageRefusedError,
            MatchKind,
            ProposalError,
        )

        with self.assertRaises(ValueError):
            ta_square.plan_shrink(0, 10, 5, 1)
        good = af.jpeg_bytes(8, 8)
        with mock.patch.object(ta_image, "IMAGE_LIMIT_BYTES", 4):
            with self.assertRaises(ImageRefusedError):
                ta_image.same_pixels(good, good)
        with mock.patch.object(ta_image, "MAX_DECODE_PIXELS", 4):
            with self.assertRaises(ImageRefusedError):
                ta_image.same_pixels(good, good)
        with self.assertRaises(StripRefusedError):
            ta_strip._icc(b"not-an-image")
        with self.assertRaises(StripRefusedError):
            ta_strip._refuse_rotated(b"not-an-image")
        with (
            mock.patch.object(
                ta_image, "same_pixels", side_effect=ImageRefusedError("boom")
            ),
            self.assertRaises(StripRefusedError),
        ):
            ta_strip._confirm(good, good)
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "alb"
            (album / ".tagsmith-art").mkdir(parents=True)
            (album / ".tagsmith-art" / ".proposal").write_text(
                "x", encoding="utf-8", newline="\n"
            )
            prop = ta_proposal.Proposal(
                source=None,
                artist="A",
                album="B",
                image_url="",
                kind=MatchKind.EXACT,
                width=8,
                height=8,
                below_min=False,
                found="2026-12-15T00:00:00Z",
                rules_digest="d",
                crop=CropKind.NONE,
                images=(),
            )
            with self.assertRaises(ProposalError):
                ta_proposal.write_proposal(album, prop, {"proposal.jpg": good})
            run_dir = Path(tmp) / "run"
            run_dir.mkdir()
            rec_path = run_dir / ta_sidecar.SIDECAR_RECORD
            for bad_doc in (
                "[]",
                json.dumps({"schema": 2, "entries": []}),
                json.dumps({"schema": 1, "entries": {}}),
                json.dumps({"schema": 1, "entries": ["not-obj"]}),
                json.dumps({"schema": 1, "entries": [{"name": "../x"}]}),
                json.dumps({"schema": 1, "entries": [{"name": "a.jpg", "existed": 1}]}),
                json.dumps(
                    {
                        "schema": 1,
                        "entries": [
                            {"name": "a.jpg", "existed": True, "sha256_before": 1}
                        ],
                    }
                ),
                json.dumps(
                    {
                        "schema": 1,
                        "entries": [{"name": "a.jpg", "existed": True, "backup": 1}],
                    }
                ),
                json.dumps(
                    {
                        "schema": 1,
                        "entries": [
                            {"name": "a.jpg", "existed": True, "sha256_after": 1}
                        ],
                    }
                ),
                json.dumps(
                    {
                        "schema": 1,
                        "entries": [{"name": "a.jpg", "existed": True, "undone": 1}],
                    }
                ),
            ):
                rec_path.write_text(bad_doc, encoding="utf-8", newline="\n")
                with self.assertRaises(ArtError):
                    ta_sidecar.read_record(run_dir)
            no_backup = ta_sidecar.SidecarEntry("a.jpg", True, "abc", None, None)
            err, changed = ta_sidecar._undo_one(album, run_dir, no_backup, (no_backup,))
            self.assertIsNotNone(err)
            self.assertFalse(changed)
            bad_path = ta_sidecar.SidecarEntry("../a.jpg", False, None, None, None)
            err2, changed2 = ta_sidecar._undo_one(album, run_dir, bad_path, (bad_path,))
            self.assertIsNotNone(err2)
            self.assertFalse(changed2)


@unittest.skipIf(
    os.environ.get("TAGSMITH_OFFLINE") == "1"
    or shutil.which(ta_strip.JPEGTRAN) is None,
    "TAGSMITH_OFFLINE=1 or jpegtran is not installed",
)
class LiveJpegtranTest(unittest.TestCase):
    """The process boundary, end to end, with the real jpegtran."""

    def test_real_jpegtran_strips_losslessly_and_keeps_icc(self) -> None:
        source = af.jpeg_bytes(64, 48, exif=True, comment=b"scan", xmp=True, icc=True)
        self.assertTrue(ta_image.probe(source).has_metadata)
        out = ta_strip.strip_picture(
            source, ImageFormat.JPEG, run=ta_strip.real_run, which=shutil.which
        )
        info = ta_image.probe(out)
        self.assertFalse(info.has_metadata)
        self.assertTrue(info.has_icc)
        self.assertTrue(ta_image.same_pixels(source, out))

    def test_real_run_reports_a_failing_program(self) -> None:
        with self.assertRaises(StripRefusedError):
            ta_strip.real_run(
                [shutil.which(ta_strip.JPEGTRAN) or "", "-bogus-option"], b"", 10.0
            )
