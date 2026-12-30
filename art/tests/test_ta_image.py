"""Tests for probing, rendering, and comparing images with Pillow."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_image  # noqa: E402 - import follows the src sys.path bootstrap
import ta_square  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import ImageFormat, ImageRefusedError  # noqa: E402


class ProbeTest(unittest.TestCase):
    def test_jpeg_and_png_are_measured(self) -> None:
        info = ta_image.probe(af.jpeg_bytes(40, 30, exif=True, icc=True))
        self.assertEqual(
            (info.format, info.width, info.height), (ImageFormat.JPEG, 40, 30)
        )
        self.assertTrue(info.has_icc and info.has_metadata)
        png = ta_image.probe(af.png_bytes(8, 8))
        self.assertEqual(
            (png.format, png.has_icc, png.has_metadata), (ImageFormat.PNG, False, False)
        )

    def test_refusals(self) -> None:
        cases = {
            "format": b"GIF89a",
            "decode": af.jpeg_bytes(8, 8)[:40],
        }
        for words, data in cases.items():
            with self.subTest(words=words), self.assertRaises(ImageRefusedError):
                ta_image.probe(data)

    def test_unidentifiable_header_is_refused(self) -> None:
        with self.assertRaises(ImageRefusedError):
            ta_image.probe(b"\xff\xd8\xff" + b"\x00" * 20)

    def test_truncated_png_structure_is_refused(self) -> None:
        # The PNG decodes fine; a structure error from the chunk reader is refused.
        data = af.png_bytes(8, 8)
        with mock.patch.object(
            ta_image.ta_png,
            "has_png_metadata",
            side_effect=ta_image.PngStructureError("x"),
        ):
            with self.assertRaises(ImageRefusedError):
                ta_image.probe(data)

    def test_a_failing_decode_is_refused(self) -> None:
        data = af.png_bytes(8, 8)
        with mock.patch.object(Image.Image, "load", side_effect=OSError("broken")):
            with self.assertRaises(ImageRefusedError) as caught:
                ta_image.probe(data)
        self.assertIn("decode", str(caught.exception))

    def test_too_many_pixels_is_refused_before_decoding(self) -> None:
        data = af.png_bytes(8, 8)
        with mock.patch.object(ta_image, "MAX_DECODE_PIXELS", 63):
            with mock.patch.object(
                Image.Image, "load", side_effect=AssertionError("decoded")
            ):
                with self.assertRaises(ImageRefusedError) as caught:
                    ta_image.probe(data)
        self.assertIn("pixels", str(caught.exception))

    def test_decompression_bomb_guard_stays_on(self) -> None:
        data = af.png_bytes(8, 8)
        with mock.patch.object(Image, "MAX_IMAGE_PIXELS", 10):
            with self.assertRaises(ImageRefusedError):
                ta_image.probe(data)

    def test_too_many_bytes_is_refused(self) -> None:
        with mock.patch.object(ta_image, "IMAGE_LIMIT_BYTES", 10):
            with self.assertRaises(ImageRefusedError):
                ta_image.probe(af.png_bytes(8, 8))

    def test_sniff_format(self) -> None:
        self.assertIs(ta_image.sniff_format(af.png_bytes(4, 4)), ImageFormat.PNG)
        self.assertIsNone(ta_image.sniff_format(b"nope"))


class RenderTest(unittest.TestCase):
    def test_square_render_is_the_planned_side_with_icc_and_nothing_else(self) -> None:
        plan = ta_square.plan_square(100, 94, 0.1)
        out = ta_image.render_square(af.jpeg_bytes(100, 94, exif=True, icc=True), plan)
        info = ta_image.probe(out)
        self.assertEqual(
            (info.format, info.width, info.height), (ImageFormat.JPEG, 97, 97)
        )
        self.assertTrue(info.has_icc)
        self.assertFalse(info.has_metadata)

    def test_png_and_palette_sources_render_as_rgb_jpeg(self) -> None:
        palette = io.BytesIO()
        Image.new("P", (10, 8)).save(palette, format="PNG")
        out = ta_image.render_square(
            palette.getvalue(), ta_square.plan_square(10, 8, 0.5)
        )
        self.assertEqual(ta_image.probe(out).format, ImageFormat.JPEG)
        with Image.open(io.BytesIO(out)) as image:
            self.assertEqual(image.mode, "RGB")

    def test_transparency_is_flattened_onto_white(self) -> None:
        clear = io.BytesIO()
        Image.new("RGBA", (4, 4), (0, 0, 0, 0)).save(clear, format="PNG")
        out = ta_image.render_square(
            clear.getvalue(), ta_square.plan_square(4, 4, 0.01)
        )
        with Image.open(io.BytesIO(out)) as image:
            self.assertGreater(
                min(image.convert("RGB").getpixel((1, 1))),  # type: ignore[arg-type]
                250,
            )

    def test_the_owners_png_can_stay_png(self) -> None:
        out = ta_image.render_square(
            af.png_bytes(10, 8), ta_square.plan_square(10, 8, 0.5), ImageFormat.PNG
        )
        self.assertEqual(ta_image.probe(out).format, ImageFormat.PNG)

    def test_resize_keeps_the_format(self) -> None:
        out = ta_image.resize_to(af.png_bytes(20, 20), (10, 10), ImageFormat.PNG)
        self.assertEqual(
            (ta_image.probe(out).format, ta_image.probe(out).width),
            (ImageFormat.PNG, 10),
        )
        jpeg = ta_image.resize_to(
            af.jpeg_bytes(20, 20), (10, 10), ImageFormat.JPEG, quality=80
        )
        self.assertEqual(ta_image.probe(jpeg).width, 10)

    def test_same_pixels(self) -> None:
        first = af.png_bytes(8, 8)
        self.assertTrue(ta_image.same_pixels(first, af.png_bytes(8, 8, text="note")))
        self.assertFalse(ta_image.same_pixels(first, af.png_bytes(8, 9)))

    def test_same_pixels_differs_on_content_and_mode(self) -> None:
        self.assertFalse(
            ta_image.same_pixels(
                af.jpeg_bytes(8, 8, color=(255, 0, 0)),
                af.jpeg_bytes(8, 8, color=(0, 0, 255)),
            )
        )
        gray = io.BytesIO()
        Image.new("L", (8, 8)).save(gray, format="PNG")
        self.assertFalse(ta_image.same_pixels(af.png_bytes(8, 8), gray.getvalue()))


class OrientationTest(unittest.TestCase):
    def test_probe_reports_the_displayed_size(self) -> None:
        info = ta_image.probe(af.jpeg_bytes(40, 30, orientation=6))
        self.assertEqual((info.width, info.height), (30, 40))

    def test_square_render_applies_orientation(self) -> None:
        source = af.jpeg_bytes(40, 30, orientation=6)
        plan = ta_square.plan_square(30, 40, 0.5)
        out = ta_image.render_square(source, plan)
        info = ta_image.probe(out)
        self.assertEqual((info.width, info.height, info.has_metadata), (35, 35, False))
        with Image.open(io.BytesIO(out)) as image:
            self.assertNotIn(0x0112, image.getexif())
            # The stored top-left corner is blue; turned upright it is top-right.
            self.assertGreater(image.convert("RGB").getpixel((33, 1))[2], 150)  # type: ignore[index]

    def test_resize_applies_orientation(self) -> None:
        out = ta_image.resize_to(
            af.jpeg_bytes(40, 30, orientation=6), (15, 20), ImageFormat.JPEG
        )
        info = ta_image.probe(out)
        self.assertEqual((info.width, info.height), (15, 20))
        with Image.open(io.BytesIO(out)) as image:
            self.assertNotIn(0x0112, image.getexif())

    def test_a_plan_for_other_dimensions_is_refused(self) -> None:
        plan = ta_square.plan_square(50, 50, 0.5)
        with self.assertRaises(ImageRefusedError):
            ta_image.render_square(af.jpeg_bytes(40, 30), plan)

    def test_a_plan_for_the_stored_size_of_a_rotated_image_is_refused(self) -> None:
        plan = ta_square.plan_square(40, 30, 0.5)
        with self.assertRaises(ImageRefusedError):
            ta_image.render_square(af.jpeg_bytes(40, 30, orientation=6), plan)

    def test_a_rotated_png_renders_upright(self) -> None:
        source = af.png_bytes(40, 30, orientation=6)
        self.assertEqual(ta_image.probe(source).width, 30)
        plan = ta_square.plan_square(30, 40, 0.5)
        out = ta_image.render_square(source, plan)
        with Image.open(io.BytesIO(out)) as image:
            self.assertNotIn(0x0112, image.getexif())
            # The stored top-left corner is blue; turned upright it is top-right.
            self.assertGreater(image.convert("RGB").getpixel((33, 1))[2], 150)  # type: ignore[index]

    def test_a_malformed_orientation_never_crashes_probe_or_render(self) -> None:
        for value in (0, 9, "x"):
            with self.subTest(value=value):
                source = af.jpeg_bytes(40, 30, orientation=value)
                info = ta_image.probe(source)
                self.assertEqual((info.width, info.height), (40, 30))
                plan = ta_square.plan_square(40, 30, 0.5)
                out = ta_image.render_square(source, plan)
                self.assertEqual(ta_image.probe(out).width, 35)

    def test_a_size_under_one_pixel_is_refused(self) -> None:
        for size in ((0, 5), (5, 0)):
            fake = mock.MagicMock()
            fake.__enter__.return_value.size = size
            with (
                self.subTest(size=size),
                mock.patch.object(ta_image, "_open", return_value=fake),
                self.assertRaises(ImageRefusedError) as caught,
            ):
                ta_image.probe(af.png_bytes(8, 8))
            self.assertIn("pixel", str(caught.exception))

    def test_same_pixels_refuses_an_undecodable_image(self) -> None:
        good = af.png_bytes(8, 8)
        with mock.patch.object(Image.Image, "tobytes", side_effect=OSError("cut")):
            with self.assertRaises(ImageRefusedError):
                ta_image.same_pixels(good, good)
