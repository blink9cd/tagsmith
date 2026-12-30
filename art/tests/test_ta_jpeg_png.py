"""Unit and property tests for the JPEG and PNG structure readers."""

from __future__ import annotations

import struct
import sys
import unittest
import zlib
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

settings.register_profile("tagsmith_ta_jpeg_png", derandomize=True, deadline=None)
settings.load_profile("tagsmith_ta_jpeg_png")

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_jpeg  # noqa: E402 - import follows the src sys.path bootstrap
import ta_png  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import JpegStructureError, PngStructureError  # noqa: E402


def _segment(marker: int, payload: bytes) -> bytes:
    """One JPEG marker segment."""
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def _chunk(kind: bytes, payload: bytes) -> bytes:
    """One PNG chunk with its CRC."""
    crc = zlib.crc32(kind + payload)
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


#: Markers a segment before the scan may carry: APP0 to APP15, COM, DQT, and DHT.
_SEGMENT_MARKERS = st.sampled_from([*range(0xE0, 0xF0), 0xFE, 0xDB, 0xC4])
#: Valid JPEG segment runs: (marker, payload) pairs ending in start-of-scan.
_JPEG_SEGMENTS = st.lists(
    st.tuples(_SEGMENT_MARKERS, st.binary(max_size=40)), max_size=8
).map(lambda segments: [*segments, (0xDA, b"\x01\x01\x00\x00\x3f\x00")])
#: Real images from the fixtures, carrying each metadata block the readers know.
_REAL_IMAGES = st.sampled_from(
    [
        af.jpeg_bytes(8, 8),
        af.jpeg_bytes(8, 8, exif=True, comment=b"c", xmp=True, icc=True),
        af.png_bytes(8, 8),
        af.png_bytes(8, 8, text="t", icc=True, orientation=6),
    ]
)
#: Valid PNG chunk runs after the header: (type, payload) pairs, IEND added after.
_PNG_CHUNKS = st.lists(
    st.tuples(
        st.sampled_from(
            [b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME", b"IDAT", b"pHYs"]
        ),
        st.binary(max_size=40),
    ),
    max_size=8,
)


class JpegTest(unittest.TestCase):
    def test_clean_pillow_jpeg_has_no_metadata(self) -> None:
        self.assertFalse(ta_jpeg.has_jpeg_metadata(af.jpeg_bytes(16, 16)))

    def test_icc_alone_is_not_metadata(self) -> None:
        self.assertFalse(ta_jpeg.has_jpeg_metadata(af.jpeg_bytes(16, 16, icc=True)))

    def test_exif_comment_and_xmp_are_metadata(self) -> None:
        for kwargs in ({"exif": True}, {"comment": b"scan"}, {"xmp": True}):
            with self.subTest(kwargs=kwargs):
                self.assertTrue(
                    ta_jpeg.has_jpeg_metadata(af.jpeg_bytes(16, 16, **kwargs))
                )

    def test_segments_stop_at_start_of_scan(self) -> None:
        segments = ta_jpeg.read_segments(af.jpeg_bytes(16, 16))
        self.assertEqual(segments[-1].marker, 0xDA)

    def test_classification(self) -> None:
        def seg(marker: int, ident: bytes) -> ta_jpeg.Segment:
            return ta_jpeg.Segment(
                marker=marker, offset=0, length=len(ident) + 2, identifier=ident
            )

        jfif = b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
        jfif_thumb = b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x10\x10"
        self.assertFalse(ta_jpeg.is_metadata(seg(0xE0, jfif)))
        self.assertTrue(ta_jpeg.is_metadata(seg(0xE0, jfif_thumb)))
        self.assertTrue(ta_jpeg.is_metadata(seg(0xE0, b"JFXX\x00\x10")))
        self.assertFalse(ta_jpeg.is_metadata(seg(0xE2, b"ICC_PROFILE\x00\x01\x01")))
        self.assertTrue(ta_jpeg.is_metadata(seg(0xE2, b"MPF\x00")))
        self.assertFalse(ta_jpeg.is_metadata(seg(0xEE, b"Adobe\x00d")))
        self.assertTrue(ta_jpeg.is_metadata(seg(0xED, b"Photoshop 3.0")))
        self.assertTrue(ta_jpeg.is_metadata(seg(0xFE, b"hello")))
        self.assertFalse(ta_jpeg.is_metadata(seg(0xDB, b"\x00")))

    def test_non_adobe_app14_is_metadata(self) -> None:
        segment = ta_jpeg.Segment(marker=0xEE, offset=0, length=6, identifier=b"Other")
        self.assertTrue(ta_jpeg.is_metadata(segment))

    def test_fill_bytes_and_standalone_markers_are_skipped(self) -> None:
        data = (
            b"\xff\xd8"
            + b"\xff\xff\xd0"
            + _segment(0xFE, b"c")
            + _segment(0xDA, b"\x00")
        )
        markers = [s.marker for s in ta_jpeg.read_segments(data)]
        self.assertEqual(markers, [0xFE, 0xDA])

    def test_malformed_inputs_raise(self) -> None:
        bad = [
            b"",
            b"\x89PNG",
            b"\xff\xd8",
            b"\xff\xd8\x00",
            b"\xff\xd8\xff",
            b"\xff\xd8\xff\xd9",
            b"\xff\xd8\xff\xd8",
            b"\xff\xd8\xff\x00",
            b"\xff\xd8\xff\xfe\x00",
            b"\xff\xd8\xff\xfe\x00\x01",
            b"\xff\xd8\xff\xfe\x00\x10ab",
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(JpegStructureError):
                ta_jpeg.read_segments(data)

    def test_too_many_segments_before_the_scan_raise(self) -> None:
        endless = b"\xff\xd8" + _segment(0xFE, b"") * 4096
        with self.assertRaises(JpegStructureError):
            ta_jpeg.read_segments(endless)

    @given(st.binary(max_size=512))
    def test_fuzz_read_segments(self, data: bytes) -> None:
        try:
            segments = ta_jpeg.read_segments(b"\xff\xd8" + data)
        except JpegStructureError:
            return
        self.assertEqual(segments[-1].marker, 0xDA)
        for segment in segments:
            self.assertGreaterEqual(segment.length, 2)

    @given(_JPEG_SEGMENTS, st.binary(max_size=64))
    def test_fuzz_read_segments_of_valid_files(
        self, segments: list[tuple[int, bytes]], scan: bytes
    ) -> None:
        data = b"\xff\xd8" + b"".join(_segment(m, p) for m, p in segments) + scan
        read = ta_jpeg.read_segments(data)
        self.assertEqual([s.marker for s in read], [m for m, _p in segments])
        self.assertEqual(
            ta_jpeg.has_jpeg_metadata(data), any(map(ta_jpeg.is_metadata, read))
        )

    @given(_REAL_IMAGES, st.integers(min_value=0, max_value=4096))
    def test_fuzz_cut_real_images_fail_only_as_structure_errors(
        self, image: bytes, cut: int
    ) -> None:
        reader = ta_jpeg.has_jpeg_metadata if image[:2] == b"\xff\xd8" else None
        try:
            if reader is not None:
                reader(image[:cut])
            else:
                ta_png.has_png_metadata(image[:cut])
        except (JpegStructureError, PngStructureError):
            self.assertLess(cut, len(image))


class PngTest(unittest.TestCase):
    def test_clean_png_has_no_metadata(self) -> None:
        self.assertFalse(ta_png.has_png_metadata(af.png_bytes(8, 8)))
        self.assertFalse(ta_png.has_png_metadata(af.png_bytes(8, 8, icc=True)))

    def test_text_chunk_is_metadata(self) -> None:
        self.assertTrue(ta_png.has_png_metadata(af.png_bytes(8, 8, text="scanned")))

    def test_malformed_inputs_raise(self) -> None:
        sig = b"\x89PNG\r\n\x1a\n"
        bad = [
            b"",
            sig,
            sig + b"\x00\x00\x00\x05IHDR",
            sig + struct.pack(">I", 0) + b"I1DR" + b"\x00" * 4,
            sig + _chunk(b"IHDR", b"\x00" * 13),
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(PngStructureError):
                ta_png.read_chunks(data)

    def test_excessive_chunk_count_raises(self) -> None:
        sig = b"\x89PNG\r\n\x1a\n"
        many = sig + _chunk(b"tEXt", b"") * 4097 + _chunk(b"IEND", b"")
        with self.assertRaises(PngStructureError):
            ta_png.read_chunks(many)

    @given(st.binary(max_size=512))
    def test_fuzz_read_chunks(self, data: bytes) -> None:
        try:
            chunks = ta_png.read_chunks(b"\x89PNG\r\n\x1a\n" + data)
        except PngStructureError:
            return
        self.assertEqual(chunks[-1].kind, b"IEND")

    @given(_PNG_CHUNKS)
    def test_fuzz_read_chunks_of_valid_files(
        self, chunks: list[tuple[bytes, bytes]]
    ) -> None:
        header = _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        body = b"".join(_chunk(kind, payload) for kind, payload in chunks)
        data = b"\x89PNG\r\n\x1a\n" + header + body + _chunk(b"IEND", b"")
        read = ta_png.read_chunks(data)
        kinds = [b"IHDR", *(kind for kind, _p in chunks), b"IEND"]
        self.assertEqual([c.kind for c in read], kinds)
        expected = any(kind in ta_png.METADATA_CHUNKS for kind in kinds)
        self.assertEqual(ta_png.has_png_metadata(data), expected)


if __name__ == "__main__":  # pragma: no cover - direct execution convenience
    unittest.main()
