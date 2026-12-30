"""Unit and property tests for `ts_tag_version`."""

from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from mutagen.id3 import ID3, TCON, TDAT, TDRC, TIT2, TYER

settings.register_profile(
    "tagsmith_ts_tag_version",
    derandomize=True,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
)
settings.load_profile("tagsmith_ts_tag_version")

_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
sys.path[:0] = [str(_SRC)]

import ts_consistency_rules as tcr  # noqa: E402 - import follows src sys.path bootstrap
import ts_errors as te  # noqa: E402 - import follows src sys.path bootstrap
import ts_inflate  # noqa: E402 - import follows src sys.path bootstrap
import ts_tag_slice as tts  # noqa: E402 - import follows src sys.path bootstrap
import ts_tag_version as tv  # noqa: E402 - import follows src sys.path bootstrap

#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_AUDIO_FRAME = b"\xff\xfb\x90\x00" + bytes(413)
_HAS_HEADER = 0x80000000
_IS_HEADER = 0x20000000
_ID3V1 = b"TAG" + bytes(125)


def setUpModule() -> None:
    """Install the mutagen inflate cap before any test reads a tag."""
    ts_inflate.install()


def _item(key: bytes, value: bytes, flags: int = 0) -> bytes:
    """Serialize one raw APEv2 item."""
    return struct.pack("<II", len(value), flags) + key + b"\x00" + value


def _ape(
    items: list[bytes], *, header: bool = False, count: int | None = None
) -> bytes:
    """Build an APEv2 tag (optionally with header) around raw *items*."""
    body = b"".join(items)
    size = len(body) + 32
    n = len(items) if count is None else count
    flags = _HAS_HEADER if header else 0
    footer = struct.pack("<8sIIII8s", b"APETAGEX", 2000, size, n, flags, bytes(8))
    if not header:
        return body + footer
    head = struct.pack(
        "<8sIIII8s", b"APETAGEX", 2000, size, n, flags | _IS_HEADER, bytes(8)
    )
    return head + body + footer


_GAIN = _item(b"MP3GAIN_MINMAX", b"000,210")
_UNDO = _item(b"mp3gain_undo", b"+003,+003,N", flags=1)
_REPLAY = _item(b"REPLAYGAIN_TRACK_GAIN", b"-6.5 dB")
_COMMENT = _item(b"Comment", b"hello")
_ARTIST = _item(b"Artist", b"Band")


def _slice(tail: bytes) -> tts.TagSlice:
    """Slice an in-memory MP3 of one audio frame followed by *tail*."""
    return tts.slice_bytes(_AUDIO_FRAME + tail)


def _v24(*frames: object) -> ID3:
    """Return an in-memory ID3v2.4 tag holding *frames*."""
    id3 = ID3()
    for frame in frames:
        id3.add(frame)
    return id3


class KeptApeKeyTest(unittest.TestCase):
    """`is_kept_ape_key` prefix matching."""

    def test_prefix_is_case_insensitive(self) -> None:
        self.assertTrue(tv.is_kept_ape_key("MP3GAIN_MINMAX"))
        self.assertTrue(tv.is_kept_ape_key("mp3gain_undo"))
        self.assertTrue(tv.is_kept_ape_key("REPLAYGAIN_TRACK_GAIN"))
        self.assertTrue(tv.is_kept_ape_key("replaygain_album_peak"))
        self.assertFalse(tv.is_kept_ape_key("MP3GAIN"))
        self.assertFalse(tv.is_kept_ape_key("REPLAYGAIN"))
        self.assertFalse(tv.is_kept_ape_key("Comment"))


class FilterApeTailTest(unittest.TestCase):
    """The pure APEv2 parser and `MP3GAIN_*`/`REPLAYGAIN_*` filter."""

    def test_empty_input_returns_empty(self) -> None:
        self.assertEqual(tv.filter_ape_tail(b""), b"")

    def test_only_stray_items_returns_empty(self) -> None:
        self.assertEqual(tv.filter_ape_tail(_ape([_ARTIST, _COMMENT])), b"")

    def test_mixed_keeps_only_gain_items_reparseable(self) -> None:
        out = tv.filter_ape_tail(_ape([_ARTIST, _GAIN, _COMMENT, _UNDO, _REPLAY]))
        self.assertEqual(out, _ape([_GAIN, _UNDO, _REPLAY], header=True))
        info = _slice(out)
        self.assertTrue(info.has_ape)
        self.assertEqual(info.tail_start, len(_AUDIO_FRAME))
        self.assertEqual(info.file_size, len(_AUDIO_FRAME) + len(out))

    def test_only_mp3gain_items_kept_with_header_input(self) -> None:
        out = tv.filter_ape_tail(_ape([_GAIN, _UNDO], header=True))
        self.assertEqual(out, _ape([_GAIN, _UNDO], header=True))

    def test_output_is_idempotent(self) -> None:
        once = tv.filter_ape_tail(_ape([_UNDO, _COMMENT]))
        self.assertEqual(tv.filter_ape_tail(once), once)

    def test_malformed_ape_raises(self) -> None:
        good = _ape([_GAIN])
        bad_header = b"XXXXXXXX" + _ape([_GAIN], header=True)[8:]
        cases = {
            "short": b"APETAGEX",
            "no_magic": bytes(40),
            "with_id3v1_after": good + _ID3V1,
            "size_too_small": good[:-20] + struct.pack("<I", 8) + good[-16:],
            "size_mismatch": b"\x00" + good,
            "bad_header_magic": bad_header,
            "count_too_big": _ape([_GAIN], count=500),
            "count_too_small": _ape([_GAIN, _UNDO], count=1),
            "count_overruns": _ape([_GAIN], count=2),
            "value_overruns": _ape([struct.pack("<II", 99, 0) + b"MP3GAIN_X\x00ab"]),
            "unterminated_key": _ape([struct.pack("<II", 0, 0) + b"MP3GAIN_X"]),
            "empty_key": _ape([struct.pack("<II", 0, 0) + b"\x00\x00"]),
            "nonascii_key": _ape([_item(b"MP3GAIN_\xff", b"1")]),
            "item_header_truncated": _ape([_GAIN + b"\x01\x02"], count=2),
            "one_char_key": _ape([_item(b"A", b"1")]),
            "key_too_long": _ape([_item(b"MP3GAIN_" + b"K" * 248, b"1")]),
        }
        for name, data in cases.items():
            with self.subTest(case=name), self.assertRaises(te.TagSliceError):
                tv.filter_ape_tail(data)

    def test_key_length_bounds_accepted(self) -> None:
        longest = _item(b"MP3GAIN_" + b"K" * 247, b"1")
        self.assertEqual(
            tv.filter_ape_tail(_ape([_item(b"AB", b"1"), longest])),
            _ape([longest], header=True),
        )

    @given(st.binary(max_size=512))
    def test_fuzz_filter_ape_tail(self, data: bytes) -> None:
        try:
            once = tv.filter_ape_tail(data)
        except te.TagSliceError:
            return
        self.assertEqual(tv.filter_ape_tail(once), once)

    @given(
        st.lists(
            st.tuples(
                st.sampled_from(
                    [b"MP3GAIN_A", b"mp3gain_b", b"REPLAYGAIN_C", b"Comment", b"Artist"]
                ),
                st.binary(max_size=16),
            ),
            max_size=6,
        ),
        st.booleans(),
    )
    def test_property_valid_tags_keep_only_gain_items(
        self, items: list[tuple[bytes, bytes]], header: bool
    ) -> None:
        raw = _ape([_item(key, value) for key, value in items], header=header)
        prefixes = (b"MP3GAIN_", b"REPLAYGAIN_")
        kept = [_item(k, v) for k, v in items if k.upper().startswith(prefixes)]
        expected = _ape(kept, header=True) if kept else b""
        self.assertEqual(tv.filter_ape_tail(raw), expected)


class ReplayGainKeptTest(unittest.TestCase):
    """Regression: MP3Gain's `REPLAYGAIN_*` APEv2 items survive the tail filter.

    On real files those items are the only copy of the ReplayGain values, so a filter
    that kept only `MP3GAIN_*` silently deleted them.
    """

    _GAIN_ITEMS = (
        _item(b"MP3GAIN_MINMAX", b"000,210"),
        _item(b"MP3GAIN_UNDO", b"+003,+003,N"),
        _item(b"REPLAYGAIN_TRACK_GAIN", b"-6.5 dB"),
        _item(b"REPLAYGAIN_TRACK_PEAK", b"0.98"),
    )

    def _plan(self, tail: bytes) -> tv.TagVersionPlan:
        """Plan a clean ID3v2.4 tag against a one-frame MP3 carrying *tail*."""
        return tv.plan_tag_version(_v24(), _slice(tail), tail, tcr.CheckAction.FIX)

    def test_filter_keeps_mp3gain_and_replaygain_and_drops_the_rest(self) -> None:
        out = tv.filter_ape_tail(_ape([*self._GAIN_ITEMS, _COMMENT]))
        self.assertEqual(out, _ape(list(self._GAIN_ITEMS), header=True))

    def test_mp3gain_and_replaygain_only_tail_needs_no_work(self) -> None:
        album_gain = _item(b"replaygain_album_gain", b"-7.0 dB")
        plan = self._plan(_ape([*self._GAIN_ITEMS, album_gain]))
        self.assertFalse(plan.filter_ape)
        self.assertEqual(plan.findings, ())
        self.assertFalse(plan.needs_work)

    def test_finding_names_both_kept_prefixes(self) -> None:
        plan = self._plan(_ape([*self._GAIN_ITEMS, _COMMENT]))
        self.assertTrue(plan.filter_ape)
        self.assertEqual(len(plan.findings), 1)
        self.assertIn("MP3GAIN_* and REPLAYGAIN_*", plan.findings[0])

    def test_replaygain_only_tail_is_kept(self) -> None:
        plan = self._plan(_ape([_REPLAY]))
        self.assertFalse(plan.filter_ape)
        self.assertEqual(plan.findings, ())


class ApeRegionTest(unittest.TestCase):
    """`ape_region` isolates the APEv2 bytes from a `read_tail_bytes` tail."""

    def test_strips_trailing_id3v1(self) -> None:
        tail = _ape([_GAIN]) + _ID3V1
        self.assertEqual(tv.ape_region(_slice(tail), tail), _ape([_GAIN]))

    def test_no_ape_returns_empty(self) -> None:
        self.assertEqual(tv.ape_region(_slice(_ID3V1), _ID3V1), b"")

    def test_tail_length_mismatch_raises(self) -> None:
        tail = _ape([_GAIN])
        with self.assertRaises(te.TagSliceError):
            tv.ape_region(_slice(tail), tail + b"x")


class PlanTagVersionTest(unittest.TestCase):
    """`plan_tag_version` detection, consolidation, and action handling."""

    def _plan(
        self,
        id3: ID3,
        tail: bytes = b"",
        action: tcr.CheckAction = tcr.CheckAction.FIX,
    ) -> tv.TagVersionPlan:
        """Plan *id3* against a one-frame MP3 carrying *tail*."""
        return tv.plan_tag_version(id3, _slice(tail), tail, action)

    def test_clean_v24_needs_nothing(self) -> None:
        plan = self._plan(_v24(TIT2(encoding=3, text=["x"])))
        self.assertEqual(plan, tv.TagVersionPlan())
        self.assertFalse(plan.needs_work)

    def test_v23_loaded_from_file_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "t.mp3"
            path.write_bytes(_AUDIO_FRAME)
            _v24(TIT2(encoding=1, text=["x"])).save(path, v2_version=3)
            id3 = ID3(path, translate=False, load_v1=False)
        plan = self._plan(id3)
        self.assertTrue(plan.needs_v24_upgrade)
        self.assertTrue(plan.needs_work)
        self.assertIn("ID3v2.3", plan.findings[0])

    def test_tyer_and_tdat_consolidate(self) -> None:
        id3 = _v24(TYER(encoding=0, text=["2001"]), TDAT(encoding=0, text=["1403"]))
        plan = self._plan(id3)
        self.assertEqual(plan.consolidate_date, "2001-03-14")
        self.assertEqual(plan.remove_legacy_date_frames, ("TYER", "TDAT"))

    def test_tyer_alone_consolidates_year(self) -> None:
        plan = self._plan(_v24(TYER(encoding=0, text=[" 1999 "])))
        self.assertEqual(plan.consolidate_date, "1999")
        self.assertEqual(plan.remove_legacy_date_frames, ("TYER",))

    def test_invalid_tdat_keeps_year_only(self) -> None:
        for tdat in ("3102", "x", "0000"):
            with self.subTest(tdat=tdat):
                id3 = _v24(
                    TYER(encoding=0, text=["2001"]), TDAT(encoding=0, text=[tdat])
                )
                plan = self._plan(id3)
                self.assertEqual(plan.consolidate_date, "2001")
                self.assertEqual(plan.remove_legacy_date_frames, ("TYER", "TDAT"))

    def test_tyer_redundant_with_tdrc_only_removes(self) -> None:
        id3 = _v24(TDRC(encoding=0, text=["2001"]), TYER(encoding=0, text=["2001"]))
        plan = self._plan(id3)
        self.assertIsNone(plan.consolidate_date)
        self.assertEqual(plan.remove_legacy_date_frames, ("TYER",))

    def test_year_only_tdrc_upgraded_from_tdat(self) -> None:
        id3 = _v24(
            TDRC(encoding=0, text=["2001"]),
            TYER(encoding=0, text=["2001"]),
            TDAT(encoding=0, text=["1403"]),
        )
        plan = self._plan(id3)
        self.assertEqual(plan.consolidate_date, "2001-03-14")
        self.assertEqual(plan.remove_legacy_date_frames, ("TYER", "TDAT"))
        self.assertIn("TDRC 2001-03-14", plan.findings[0])

    def test_tyer_disagreeing_with_tdrc_is_dropped(self) -> None:
        id3 = _v24(
            TDRC(encoding=0, text=["2001"]),
            TYER(encoding=0, text=["1999"]),
            TDAT(encoding=0, text=["1403"]),
        )
        plan = self._plan(id3)
        self.assertIsNone(plan.consolidate_date)
        self.assertEqual(plan.remove_legacy_date_frames, ("TYER", "TDAT"))
        self.assertNotIn("duplicate", plan.findings[0])
        self.assertIn("in favor of TDRC", plan.findings[0])

    def test_full_tdrc_with_legacy_frames_only_removes(self) -> None:
        id3 = _v24(
            TDRC(encoding=0, text=["2001-03-14"]),
            TYER(encoding=0, text=["2001"]),
            TDAT(encoding=0, text=["1403"]),
        )
        plan = self._plan(id3)
        self.assertIsNone(plan.consolidate_date)
        self.assertEqual(plan.remove_legacy_date_frames, ("TYER", "TDAT"))
        self.assertIn("redundant", plan.findings[0])

    def test_blank_or_non_year_tdrc_is_replaced_from_tyer(self) -> None:
        # Regression: a blank TDRC once won over a valid TYER, which was dropped.
        for tdrc in (" ", "unknown"):
            with self.subTest(tdrc=tdrc):
                id3 = _v24(
                    TDRC(encoding=0, text=[tdrc]), TYER(encoding=0, text=["1999"])
                )
                plan = self._plan(id3)
                self.assertEqual(plan.consolidate_date, "1999")
                self.assertEqual(plan.remove_legacy_date_frames, ("TYER",))
                self.assertIn("consolidate into TDRC 1999", plan.findings[0])

    def test_unusable_year_is_reported_not_removed(self) -> None:
        for frames in (
            [TYER(encoding=0, text=["99"])],
            [TYER(encoding=0, text=[])],
            [TDAT(encoding=0, text=["1403"])],
        ):
            with self.subTest(frames=frames):
                plan = self._plan(_v24(*frames))
                self.assertIsNone(plan.consolidate_date)
                self.assertEqual(plan.remove_legacy_date_frames, ())
                self.assertEqual(len(plan.findings), 1)
                self.assertTrue(plan.needs_work)

    def test_duplicate_tcon_deduplicated_in_order(self) -> None:
        plan = self._plan(_v24(TCON(encoding=3, text=["Rock", "Pop", "Rock"])))
        self.assertEqual(plan.consolidate_genres, ("Rock", "Pop"))

    def test_distinct_tcon_left_alone(self) -> None:
        plan = self._plan(_v24(TCON(encoding=3, text=["Rock", "Pop"])))
        self.assertIsNone(plan.consolidate_genres)

    def test_id3v1_tail_stripped(self) -> None:
        plan = self._plan(_v24(), _ID3V1)
        self.assertTrue(plan.strip_id3v1)
        self.assertFalse(plan.filter_ape)
        self.assertFalse(plan.has_kept_ape)

    def test_gain_only_ape_needs_no_rewrite(self) -> None:
        plan = self._plan(_v24(), _ape([_GAIN, _UNDO]))
        self.assertFalse(plan.filter_ape)
        self.assertTrue(plan.has_kept_ape)
        self.assertEqual(plan.findings, ())

    def test_mixed_ape_with_id3v1_filters(self) -> None:
        plan = self._plan(_v24(), _ape([_GAIN, _COMMENT]) + _ID3V1)
        self.assertTrue(plan.filter_ape)
        self.assertTrue(plan.has_kept_ape)
        self.assertTrue(plan.strip_id3v1)
        self.assertEqual(len(plan.findings), 2)

    def test_stray_only_ape_filters_to_nothing(self) -> None:
        plan = self._plan(_v24(), _ape([_COMMENT]))
        self.assertTrue(plan.filter_ape)
        self.assertFalse(plan.has_kept_ape)

    def test_empty_ape_tag_is_stripped(self) -> None:
        plan = self._plan(_v24(), _ape([]))
        self.assertTrue(plan.filter_ape)
        self.assertFalse(plan.has_kept_ape)
        self.assertEqual(len(plan.findings), 1)

    def test_report_matches_fix_and_ignore_is_empty(self) -> None:
        id3 = ID3()
        id3.version = (2, 3, 0)
        id3.add(TYER(encoding=0, text=["2001"]))
        tail = _ape([_COMMENT]) + _ID3V1
        fix = self._plan(id3, tail, tcr.CheckAction.FIX)
        self.assertEqual(self._plan(id3, tail, tcr.CheckAction.REPORT), fix)
        self.assertTrue(fix.needs_v24_upgrade)
        self.assertEqual(len(fix.findings), 4)
        ignored = self._plan(id3, tail, tcr.CheckAction.IGNORE)
        self.assertEqual(ignored, tv.TagVersionPlan())

    def test_plan_does_not_mutate_id3(self) -> None:
        id3 = _v24(
            TYER(encoding=0, text=["2001"]),
            TCON(encoding=3, text=["Rock", "Rock"]),
        )
        before = id3.pprint()
        self._plan(id3)
        self.assertEqual(id3.pprint(), before)


if __name__ == "__main__":  # pragma: no cover - direct script entry point
    unittest.main()
