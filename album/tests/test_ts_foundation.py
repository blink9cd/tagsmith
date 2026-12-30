"""Foundation tests for tagsmith: located, layout, errors, inflate cap, and char types.

Covers `ts_located`, `ts_layout`, `ts_errors`, `ts_inflate` (including real mutagen
compressed ID3v2.3 and ID3v2.4 frames, cumulative tag budget, and Hypothesis fuzzing),
and `ts_char_types`.
"""

from __future__ import annotations

import errno
import struct
import sys
import tempfile
import tracemalloc
import unittest
import zlib
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest import mock

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from mutagen import MutagenError
from mutagen.id3 import ID3
from mutagen.id3 import _frames as id3_frames
from mutagen.id3 import _tags as id3_tags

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

import ts_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ak_errors  # noqa: E402 - import follows ts_located bootstrap
import ts_char_types as ct  # noqa: E402 - import follows ts_located bootstrap
import ts_errors as te  # noqa: E402 - import follows ts_located bootstrap
import ts_inflate as ti  # noqa: E402 - import follows ts_located bootstrap
import ts_layout as tl  # noqa: E402 - import follows ts_located bootstrap

#: A cap low enough that a bomb past it builds and reads quickly in tests.
_TEST_CAP = 256 * 1024
#: How far past the cap a bomb inflates: several chunks, so counting stops early.
_PAST_CAP = 4 * ti.INFLATE_CHUNK_BYTES
#: Peak allocation ceiling when refusing a bomb at the real cap.
_REFUSED_PEAK_BYTES = 2 * 1024 * 1024
#: ID3v2 minor version numbers.
_V23 = 3
_V24 = 4
#: Minimal valid MPEG1 Layer3 silent frame header + padding (128 kbps, 44.1 kHz, 417 bytes).
_SILENT_MP3_FRAME = b"\xff\xfb\x90\x00" + bytes(413)


def _syncsafe(value: int) -> bytes:
    """Encode *value* as a 4-byte ID3 syncsafe integer."""
    return bytes(
        (
            (value >> 21) & 0x7F,
            (value >> 14) & 0x7F,
            (value >> 7) & 0x7F,
            value & 0x7F,
        )
    )


def _deflated(size: int) -> bytes:
    """Return a zlib stream that inflates to *size* zero bytes."""
    return zlib.compress(bytes(size), zlib.Z_BEST_COMPRESSION)


def _compressed_frame(minor: int, frame_id: bytes, body: bytes) -> bytes:
    """Build a compressed ID3v2.3 or ID3v2.4 frame with *frame_id* and *body*."""
    stream = zlib.compress(body, zlib.Z_BEST_COMPRESSION)
    if minor == _V23:
        payload = struct.pack(">I", len(body)) + stream
        size_bytes = struct.pack(">I", len(payload))
        flags = b"\x00\x80"  # compression flag
    else:
        payload = _syncsafe(len(body)) + stream
        size_bytes = _syncsafe(len(payload))
        flags = b"\x00\x09"  # compression + data-length indicator
    return frame_id + size_bytes + flags + payload


def _title_frame(minor: int, title: str = "Sample Title") -> bytes:
    """Build an uncompressed TIT2 frame for *minor*."""
    payload = b"\x03" + title.encode("utf-8")
    size_bytes = (
        struct.pack(">I", len(payload)) if minor == _V23 else _syncsafe(len(payload))
    )
    return b"TIT2" + size_bytes + b"\x00\x00" + payload


def _write_id3_mp3(path: Path, minor: int, *frames: bytes) -> Path:
    """Write an ID3v2.*minor* tag with *frames* followed by a silent MP3 frame."""
    body = b"".join(frames)
    header = b"ID3" + bytes((minor, 0, 0)) + _syncsafe(len(body))
    path.write_bytes(header + body + _SILENT_MP3_FRAME)
    return path


class LayoutTest(unittest.TestCase):
    """`ts_layout` exposes tagsmith's ToolLayout and MP3 filename predicate."""

    def test_layout_fields(self) -> None:
        self.assertEqual(tl.TAGSMITH_LAYOUT.tool_name, "tagsmith")
        self.assertEqual(tl.TAGSMITH_LAYOUT.run_folder_name, ".tagsmith")
        self.assertEqual(tl.TAGSMITH_LAYOUT.lock_name, "lock")
        self.assertIs(tl.TAGSMITH_LAYOUT.is_track_name, tl.is_mp3_name)

    def test_is_mp3_name_is_case_insensitive(self) -> None:
        self.assertEqual(tl.MP3_SUFFIX, ".mp3")
        self.assertTrue(tl.is_mp3_name("01-track.mp3"))
        self.assertTrue(tl.is_mp3_name("01-TRACK.MP3"))
        self.assertTrue(tl.is_mp3_name("song.Mp3"))
        self.assertFalse(tl.is_mp3_name("song.flac"))
        self.assertFalse(tl.is_mp3_name("song.mp3.bak"))


class ErrorsTest(unittest.TestCase):
    """`ts_errors` aliases AlbumKitError, re-exports shared errors, and adds tagsmith ones."""

    def test_base_alias_and_reexports(self) -> None:
        self.assertIs(te.TagsmithError, ak_errors.AlbumKitError)
        self.assertIs(te.ManifestSchemaError, ak_errors.ManifestSchemaError)
        self.assertIs(te.ConfigError, ak_errors.ConfigError)
        self.assertIs(te.AlbumUnusableError, ak_errors.AlbumUnusableError)
        self.assertIs(te.NoRunError, ak_errors.NoRunError)
        self.assertIs(te.UnreadableRunError, ak_errors.UnreadableRunError)
        self.assertIs(te.TrackNotInRunError, ak_errors.TrackNotInRunError)
        self.assertIs(te.ReadBackError, ak_errors.ReadBackError)

    def test_tagsmith_specific_errors_inherit_from_base(self) -> None:
        self.assertTrue(issubclass(te.TagSliceError, te.TagsmithError))
        self.assertTrue(issubclass(te.AudioChangedError, te.TagsmithError))
        self.assertTrue(issubclass(te.TagSliceError, ak_errors.AlbumKitError))
        self.assertTrue(issubclass(te.AudioChangedError, ak_errors.AlbumKitError))


class InflateTest(unittest.TestCase):
    """`ts_inflate` caps compressed ID3 frame and tag inflation."""

    def setUp(self) -> None:
        ti.install()
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name).resolve()

    def test_install_is_idempotent_and_binds_mutagen_hooks(self) -> None:
        ti.install()
        ti.install()
        self.assertIs(id3_frames.zlib, ti.BOUNDED_ZLIB)
        self.assertIs(id3_tags.read_frames, ti._bounded_read_frames)

    def test_cap_exceeds_max_picture_bytes(self) -> None:
        self.assertGreater(ti.MAX_INFLATED_BYTES, ti.MAX_PICTURE_BYTES)

    def test_within_limit_inflates_whole(self) -> None:
        payload = bytes(range(256)) * 1000
        stream = zlib.compress(payload)
        self.assertEqual(ti.count_inflated(stream, len(payload)), len(payload))
        self.assertEqual(ti.inflate_bounded(stream, len(payload)), payload)

    def test_one_byte_past_limit_raises_efbig(self) -> None:
        with self.assertRaises(ti.InflateOverCapError) as caught:
            ti.inflate_bounded(_deflated(1001), 1000)
        self.assertIsInstance(caught.exception, OSError)
        self.assertEqual(caught.exception.errno, errno.EFBIG)

    def test_counting_stops_a_chunk_past_limit(self) -> None:
        counted = ti.count_inflated(_deflated(10 * ti.INFLATE_CHUNK_BYTES), 1)
        self.assertEqual(counted, ti.INFLATE_CHUNK_BYTES)

    def test_malformed_and_truncated_streams_raise_zlib_error(self) -> None:
        with self.assertRaises(zlib.error):
            ti.inflate_bounded(b"not-a-zlib-stream", _TEST_CAP)
        with self.assertRaises(zlib.error):
            ti.inflate_bounded(_deflated(1000)[:-6], _TEST_CAP)

    def test_bounded_zlib_forwards_other_attributes(self) -> None:
        self.assertIs(ti.BOUNDED_ZLIB.error, zlib.error)
        self.assertIs(ti.BOUNDED_ZLIB.compress, zlib.compress)

    def test_tag_budget_caps_direct_decompress_calls(self) -> None:
        stream = _deflated(64)
        self.assertEqual(ti.BOUNDED_ZLIB.decompress(stream), bytes(64))
        with ti.tag_budget(limit=100):
            self.assertEqual(ti.BOUNDED_ZLIB.decompress(stream), bytes(64))
            with self.assertRaises(ti.InflateOverCapError):
                ti.BOUNDED_ZLIB.decompress(stream)

    def test_mutagen_refuses_oversized_compressed_frame_v23_and_v24(self) -> None:
        for minor in (_V23, _V24):
            with self.subTest(minor=minor):
                bomb = _compressed_frame(
                    minor, b"PRIV", b"id\x00" + bytes(_TEST_CAP + _PAST_CAP)
                )
                track = _write_id3_mp3(
                    self.tmp / f"bomb-{minor}.mp3", minor, _title_frame(minor), bomb
                )
                with (
                    mock.patch.object(ti, "MAX_INFLATED_BYTES", _TEST_CAP),
                    self.assertRaises(MutagenError),
                ):
                    ID3(track)

    def test_mutagen_reads_compressed_frame_within_cap(self) -> None:
        for minor in (_V23, _V24):
            with self.subTest(minor=minor):
                frame = _compressed_frame(minor, b"PRIV", b"id\x00" + bytes(1024))
                track = _write_id3_mp3(
                    self.tmp / f"ok-{minor}.mp3", minor, _title_frame(minor), frame
                )
                with mock.patch.object(ti, "MAX_INFLATED_BYTES", _TEST_CAP):
                    tags = ID3(track)
                self.assertEqual(str(tags["TIT2"]), "Sample Title")

    def test_mutagen_refuses_cumulative_multi_frame_bomb(self) -> None:
        half = _TEST_CAP // 2
        for minor in (_V23, _V24):
            with self.subTest(minor=minor):
                frames = tuple(
                    _compressed_frame(
                        minor, b"PRIV", f"id-{i}\x00".encode("latin-1") + bytes(half)
                    )
                    for i in range(3)
                )
                track = _write_id3_mp3(
                    self.tmp / f"multi-{minor}.mp3",
                    minor,
                    _title_frame(minor),
                    *frames,
                )
                with (
                    mock.patch.object(ti, "MAX_INFLATED_BYTES", _TEST_CAP),
                    self.assertRaises(MutagenError),
                ):
                    ID3(track)

    def test_refused_bomb_at_real_cap_uses_bounded_memory(self) -> None:
        stream = _deflated(ti.MAX_INFLATED_BYTES + _PAST_CAP)
        tracemalloc.start()
        try:
            with self.assertRaises(ti.InflateOverCapError):
                ti.inflate_bounded(stream, ti.MAX_INFLATED_BYTES)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, _REFUSED_PEAK_BYTES)

    @given(st.binary(max_size=4096), st.integers(min_value=0, max_value=9))
    def test_fuzz_count_inflated(self, payload: bytes, level: int) -> None:
        stream = zlib.compress(payload, level)
        self.assertEqual(ti.count_inflated(stream, len(payload)), len(payload))
        self.assertEqual(ti.inflate_bounded(stream, len(payload)), payload)


class CharTypesTest(unittest.TestCase):
    """`ts_char_types` defines presets, actions, kinds, and immutable CharRules."""

    def test_enum_members(self) -> None:
        self.assertEqual(
            {member.name for member in ct.CharPreset},
            {"KEYS_ONLY", "KEYS_AND_ACCENTS", "MAC_KEYBOARD"},
        )
        self.assertEqual(
            {member.name for member in ct.CharAction},
            {"FIX", "REPORT", "IGNORE"},
        )
        self.assertEqual(
            {member.name for member in ct.CharKind},
            {
                "COMPATIBILITY",
                "CURLY_QUOTES",
                "DASHES_ELLIPSIS",
                "INVISIBLE",
                "ACCENTS",
            },
        )

    def test_char_rules_is_frozen_and_freezes_actions(self) -> None:
        source_actions = {
            ct.CharKind.COMPATIBILITY: ct.CharAction.FIX,
            ct.CharKind.CURLY_QUOTES: ct.CharAction.FIX,
            ct.CharKind.DASHES_ELLIPSIS: ct.CharAction.REPORT,
            ct.CharKind.INVISIBLE: ct.CharAction.FIX,
            ct.CharKind.ACCENTS: ct.CharAction.IGNORE,
        }
        rules = ct.CharRules(
            preset=ct.CharPreset.KEYS_AND_ACCENTS,
            actions=source_actions,
            keep_values=frozenset({"Café"}),
        )
        source_actions[ct.CharKind.ACCENTS] = ct.CharAction.FIX
        self.assertEqual(rules.actions[ct.CharKind.ACCENTS], ct.CharAction.IGNORE)
        self.assertEqual(rules.preset, ct.CharPreset.KEYS_AND_ACCENTS)
        self.assertEqual(rules.keep_values, frozenset({"Café"}))
        with self.assertRaises(FrozenInstanceError):
            rules.preset = ct.CharPreset.KEYS_ONLY  # type: ignore[misc]
        with self.assertRaises(TypeError):
            rules.actions[ct.CharKind.ACCENTS] = ct.CharAction.FIX  # type: ignore[index]

    def test_char_rules_defaults_keep_values_to_empty_frozenset(self) -> None:
        actions = {kind: ct.CharAction.FIX for kind in ct.CharKind}
        rules = ct.CharRules(preset=ct.CharPreset.KEYS_ONLY, actions=actions)
        self.assertEqual(rules.keep_values, frozenset())

    def test_char_rules_rejects_missing_char_kind(self) -> None:
        incomplete = {
            ct.CharKind.COMPATIBILITY: ct.CharAction.FIX,
        }
        with self.assertRaisesRegex(ValueError, "missing"):
            ct.CharRules(preset=ct.CharPreset.MAC_KEYBOARD, actions=incomplete)


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
