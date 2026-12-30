"""Unit and Hypothesis property tests for `ts_tag_slice`."""

from __future__ import annotations

import hashlib
import struct
import sys
import tempfile
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

settings.register_profile(
    "deterministic",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("deterministic")

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_errors as te  # noqa: E402 - import follows src sys.path bootstrap
import ts_tag_slice as ts  # noqa: E402 - import follows src sys.path bootstrap

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_AUDIO_FRAME = b"\xff\xfb\x90\x00" + bytes(413)
#: APEv2 flags bit 31 indicating a 32-byte header precedes the tag items.
_APE_FLAG_HAS_HEADER = 0x80000000


def _syncsafe(value: int) -> bytes:
    """Encode *value* as a 4-byte ID3v2 syncsafe integer."""
    return bytes(
        (
            (value >> 21) & 0x7F,
            (value >> 14) & 0x7F,
            (value >> 7) & 0x7F,
            value & 0x7F,
        )
    )


def _id3v2_tag(
    body: bytes,
    *,
    major: int = 3,
    minor: int = 0,
    flags: int = 0,
    footer: bytes = b"",
) -> bytes:
    """Build a raw ID3v2 header + *body* + optional *footer*."""
    header = b"ID3" + bytes((major, minor, flags)) + _syncsafe(len(body))
    return header + body + footer


def _id3v1_tag(title: bytes = b"Sample") -> bytes:
    """Build a 128-byte ID3v1 tag starting with ``TAG``."""
    return (b"TAG" + title).ljust(128, b"\x00")[:128]


def _apev2_tag(
    body: bytes,
    *,
    has_header: bool = False,
    size_override: int | None = None,
    version: int = 2000,
) -> bytes:
    """Build an APEv2 tag with optional 32-byte header and 32-byte footer."""
    flags = _APE_FLAG_HAS_HEADER if has_header else 0
    footer_size = len(body) + 32 if size_override is None else size_override
    footer = struct.pack(
        "<8sIIII8s", b"APETAGEX", version, footer_size, 0, flags, bytes(8)
    )
    header = (
        struct.pack(
            "<8sIIII8s",
            b"APETAGEX",
            version,
            footer_size,
            0,
            flags | 0x20000000,
            bytes(8),
        )
        if has_header
        else b""
    )
    return header + body + footer


def _sha256(data: bytes) -> str:
    """Return lowercase SHA-256 hex digest of *data*."""
    return hashlib.sha256(data).hexdigest()


class SliceBytesTest(unittest.TestCase):
    """Pure in-memory slicing via `slice_bytes`."""

    def test_audio_only(self) -> None:
        raw = _AUDIO_FRAME * 2
        info = ts.slice_bytes(raw)
        self.assertEqual(info.head_end, 0)
        self.assertEqual(info.tail_start, len(raw))
        self.assertEqual(info.file_size, len(raw))
        self.assertFalse(info.has_id3v2)
        self.assertFalse(info.has_id3v1)
        self.assertFalse(info.has_ape)
        self.assertEqual(info.audio_sha256, _sha256(raw))
        self.assertEqual(info.file_sha256, _sha256(raw))

    def test_empty_and_tiny_inputs(self) -> None:
        for raw in (b"", b"I", b"ID"):
            with self.subTest(raw=raw):
                info = ts.slice_bytes(raw)
                self.assertEqual(info.head_end, 0)
                self.assertEqual(info.tail_start, len(raw))
                self.assertEqual(info.file_size, len(raw))
                self.assertFalse(info.has_id3v2)
                self.assertFalse(info.has_id3v1)
                self.assertFalse(info.has_ape)

    def test_tag_slice_is_frozen(self) -> None:
        info = ts.slice_bytes(_AUDIO_FRAME)
        with self.assertRaises(FrozenInstanceError):
            info.head_end = 10  # type: ignore[misc]

    def test_tag_only_zero_audio_payload(self) -> None:
        raw = _id3v2_tag(b"tag-only-payload")
        info = ts.slice_bytes(raw)
        self.assertEqual(info.head_end, len(raw))
        self.assertEqual(info.tail_start, len(raw))
        self.assertTrue(info.has_id3v2)
        self.assertFalse(info.has_id3v1)
        self.assertFalse(info.has_ape)
        self.assertEqual(info.audio_sha256, _sha256(b""))
        self.assertEqual(info.file_sha256, _sha256(raw))

    def test_single_and_stacked_id3v2_headers(self) -> None:
        tag1 = _id3v2_tag(b"frame-one")
        tag2 = _id3v2_tag(b"frame-two-longer", major=4, minor=0)
        raw = tag1 + tag2 + _AUDIO_FRAME
        info = ts.slice_bytes(raw)
        self.assertEqual(info.head_end, len(tag1) + len(tag2))
        self.assertEqual(info.tail_start, len(raw))
        self.assertTrue(info.has_id3v2)
        self.assertFalse(info.has_id3v1)
        self.assertFalse(info.has_ape)
        self.assertEqual(info.audio_sha256, _sha256(_AUDIO_FRAME))
        self.assertEqual(info.file_sha256, _sha256(raw))

    def test_id3v24_footer_flag(self) -> None:
        footer = b"3DI" + bytes((4, 0, 0x10)) + _syncsafe(5)
        tag = _id3v2_tag(b"abcde", major=4, minor=0, flags=0x10, footer=footer)
        raw = tag + _AUDIO_FRAME
        info = ts.slice_bytes(raw)
        self.assertEqual(info.head_end, len(tag))
        self.assertTrue(info.has_id3v2)
        self.assertEqual(info.audio_sha256, _sha256(_AUDIO_FRAME))

    def test_id3v2_invalid_version_bytes_rejected(self) -> None:
        for major, minor in ((0xFF, 0), (3, 0xFF)):
            with self.subTest(major=major, minor=minor):
                bad = _id3v2_tag(b"abc", major=major, minor=minor) + _AUDIO_FRAME
                with self.assertRaises(te.TagSliceError):
                    ts.slice_bytes(bad)

    def test_id3v2_invalid_syncsafe_bytes_rejected(self) -> None:
        for idx in range(4):
            with self.subTest(idx=idx):
                size_bytes = bytearray(b"\x00\x00\x00\x00")
                size_bytes[idx] = 0x80
                bad = b"ID3\x03\x00\x00" + bytes(size_bytes) + _AUDIO_FRAME
                with self.assertRaises(te.TagSliceError):
                    ts.slice_bytes(bad)

    def test_truncated_id3v2_header_and_body_rejected(self) -> None:
        cases = [
            b"ID3\x03\x00",  # fewer than 10 bytes
            _id3v2_tag(b"x" * 20)[:15],  # body truncated past EOF
            b"ID3\x04\x00\x10" + _syncsafe(5) + b"abcde" + b"short",  # footer truncated
        ]
        for bad in cases:
            with self.subTest(length=len(bad)):
                with self.assertRaises(te.TagSliceError):
                    ts.slice_bytes(bad)

    def test_id3v1_tail(self) -> None:
        v1 = _id3v1_tag()
        raw = _AUDIO_FRAME + v1
        info = ts.slice_bytes(raw)
        self.assertEqual(info.head_end, 0)
        self.assertEqual(info.tail_start, len(_AUDIO_FRAME))
        self.assertFalse(info.has_id3v2)
        self.assertTrue(info.has_id3v1)
        self.assertFalse(info.has_ape)
        self.assertEqual(info.audio_sha256, _sha256(_AUDIO_FRAME))

    def test_apev2_footer_only_and_with_header(self) -> None:
        for has_header in (False, True):
            with self.subTest(has_header=has_header):
                ape = _apev2_tag(b"item-data-1234", has_header=has_header)
                raw = _AUDIO_FRAME + ape
                info = ts.slice_bytes(raw)
                self.assertEqual(info.head_end, 0)
                self.assertEqual(info.tail_start, len(_AUDIO_FRAME))
                self.assertFalse(info.has_id3v1)
                self.assertTrue(info.has_ape)
                self.assertEqual(info.audio_sha256, _sha256(_AUDIO_FRAME))

    def test_apev2_before_id3v1_with_stacked_id3v2(self) -> None:
        head = _id3v2_tag(b"first") + _id3v2_tag(b"second", major=4)
        ape = _apev2_tag(b"MP3GAIN_MINMAX", has_header=True)
        v1 = _id3v1_tag()
        raw = head + _AUDIO_FRAME + ape + v1
        info = ts.slice_bytes(raw)
        self.assertEqual(info.head_end, len(head))
        self.assertEqual(info.tail_start, len(head) + len(_AUDIO_FRAME))
        self.assertTrue(info.has_id3v2)
        self.assertTrue(info.has_id3v1)
        self.assertTrue(info.has_ape)
        self.assertEqual(info.audio_sha256, _sha256(_AUDIO_FRAME))
        self.assertEqual(info.file_sha256, _sha256(raw))

    def test_malformed_apev2_size_rejected(self) -> None:
        too_small = _AUDIO_FRAME + _apev2_tag(b"", size_override=16)
        past_start = _AUDIO_FRAME + _apev2_tag(
            b"", size_override=len(_AUDIO_FRAME) + 64
        )
        head = _id3v2_tag(b"head")
        # APE footer fits in file, but header flag pushes start into ID3v2 head.
        overlaps_head = head + _apev2_tag(b"", has_header=True, size_override=32)[32:]
        for name, bad in (
            ("too_small", too_small),
            ("past_start", past_start),
            ("overlaps_head", overlaps_head),
        ):
            with self.subTest(case=name):
                with self.assertRaises(te.TagSliceError):
                    ts.slice_bytes(bad)

    @given(st.binary(max_size=512))
    def test_fuzz_slice_bytes(self, data: bytes) -> None:
        try:
            info = ts.slice_bytes(data)
        except te.TagSliceError:
            return
        self.assertGreaterEqual(info.head_end, 0)
        self.assertLessEqual(info.head_end, info.tail_start)
        self.assertLessEqual(info.tail_start, info.file_size)
        self.assertEqual(info.file_size, len(data))
        self.assertEqual(info.has_id3v2, info.head_end > 0)
        self.assertEqual(
            info.has_id3v1 or info.has_ape, info.tail_start < info.file_size
        )
        self.assertEqual(info.file_sha256, _sha256(data))
        self.assertEqual(
            info.audio_sha256, _sha256(data[info.head_end : info.tail_start])
        )


class FileSliceAndSpliceTest(unittest.TestCase):
    """Streaming file slicing, head/tail reads, and lossless splicing."""

    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.tmp = Path(self._dir.name)

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_slice_mp3_streams_multi_chunk_audio(self) -> None:
        head = _id3v2_tag(b"title-payload")
        audio = _AUDIO_FRAME * 400  # ~166 KiB, spans > 2 64 KiB chunks
        tail = _apev2_tag(b"ape-payload", has_header=True) + _id3v1_tag()
        raw = head + audio + tail
        track = self.tmp / "big.mp3"
        track.write_bytes(raw)

        streamed = ts.slice_mp3(track)
        in_mem = ts.slice_bytes(raw)
        self.assertEqual(streamed, in_mem)
        self.assertEqual(ts.read_head_bytes(track, streamed), head)
        self.assertEqual(ts.read_tail_bytes(track, streamed), tail)

    def test_read_head_and_tail_empty_when_absent(self) -> None:
        track = self.tmp / "plain.mp3"
        track.write_bytes(_AUDIO_FRAME)
        info = ts.slice_mp3(track)
        self.assertEqual(ts.read_head_bytes(track, info), b"")
        self.assertEqual(ts.read_tail_bytes(track, info), b"")

    def test_read_head_and_tail_reject_truncated_file(self) -> None:
        head = _id3v2_tag(b"payload")
        tail = _id3v1_tag()
        track = self.tmp / "short.mp3"
        track.write_bytes(head + _AUDIO_FRAME + tail)
        info = ts.slice_mp3(track)

        # Truncate file to 5 bytes so both head and tail reads fail.
        track.write_bytes(b"short")
        with self.assertRaises(te.TagSliceError):
            ts.read_head_bytes(track, info)
        with self.assertRaises(te.TagSliceError):
            ts.read_tail_bytes(track, info)

    def test_splice_mp3_lossless_round_trip(self) -> None:
        orig_head = _id3v2_tag(b"original-id3v2-bytes")
        audio = _AUDIO_FRAME * 200  # > 64 KiB to exercise chunk loop
        orig_tail = _apev2_tag(b"MP3GAIN_UNDO", has_header=False) + _id3v1_tag()
        orig_bytes = orig_head + audio + orig_tail

        orig_path = self.tmp / "orig.mp3"
        orig_path.write_bytes(orig_bytes)
        orig_info = ts.slice_mp3(orig_path)
        saved_head = ts.read_head_bytes(orig_path, orig_info)
        saved_tail = ts.read_tail_bytes(orig_path, orig_info)

        # Simulate mutated tags with identical audio stream.
        modified_path = self.tmp / "modified.mp3"
        modified_path.write_bytes(_id3v2_tag(b"new-tag") + audio)
        mod_info = ts.slice_mp3(modified_path)
        self.assertEqual(mod_info.audio_sha256, orig_info.audio_sha256)

        restored_path = self.tmp / "restored.mp3"
        digest = ts.splice_mp3(
            modified_path, mod_info, saved_head, saved_tail, restored_path
        )
        self.assertEqual(digest, orig_info.file_sha256)
        self.assertEqual(restored_path.read_bytes(), orig_bytes)

    def test_splice_mp3_empty_head_and_tail(self) -> None:
        src = self.tmp / "audio.mp3"
        src.write_bytes(_AUDIO_FRAME)
        info = ts.slice_mp3(src)
        dst = self.tmp / "out.mp3"
        digest = ts.splice_mp3(src, info, b"", b"", dst)
        self.assertEqual(digest, info.file_sha256)
        self.assertEqual(dst.read_bytes(), _AUDIO_FRAME)

    def test_splice_mp3_rejects_truncated_source(self) -> None:
        src = self.tmp / "trunc.mp3"
        src.write_bytes(_AUDIO_FRAME)
        info = ts.slice_mp3(src)
        src.write_bytes(b"tiny")
        with self.assertRaises(te.TagSliceError):
            ts.splice_mp3(src, info, b"", b"", self.tmp / "out.mp3")


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
