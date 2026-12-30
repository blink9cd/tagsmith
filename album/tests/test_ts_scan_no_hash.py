"""Tests for ruling R27: inspection scans tag sections without hashing audio.

`ts_tag_slice.scan_sections` finds the same boundaries and tag flags as `slice_mp3`
without reading the audio payload, and every inspection path (`inspect_album`, which
`scan`, the sweep scan and the pre-scan all call) uses it. Hashing stays on the
write path, so an apply still verifies the audio it keeps.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import mp3_fixtures as fx  # noqa: E402 - import follows src sys.path bootstrap
import ts_apply as ta  # noqa: E402 - import follows src sys.path bootstrap
import ts_inspect as ti  # noqa: E402 - import follows src sys.path bootstrap
import ts_records as tr  # noqa: E402 - import follows src sys.path bootstrap
import ts_tag_slice as tts  # noqa: E402 - import follows src sys.path bootstrap


def _no_hashing() -> mock._patch[mock.MagicMock]:
    """Patch the audio hasher to fail, so any hashing read is caught."""
    return mock.patch.object(
        tts, "_hash_stream", side_effect=AssertionError("audio was hashed")
    )


def _legacy_track(folder: Path) -> Path:
    """Write a v2.3 track with an APEv2 and an ID3v1 tail, needing Entry 1B fixes."""
    return fx.write_mp3(
        folder / "1.mp3",
        {"TIT2": "song (feat. X)", "TPE1": "A", "TALB": "B", "TRCK": "1"},
        tail=fx.ape_tail([("MP3GAIN_MINMAX", b"000,210"), ("Junk", b"y")])
        + fx.id3v1_tail(),
        v2_version=3,
    )


class ScanSectionsTest(unittest.TestCase):
    """`scan_sections` matches `slice_mp3`'s layout and never hashes."""

    def test_sections_match_the_hashing_slice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mp3 = _legacy_track(Path(tmp))
            full = tts.slice_mp3(mp3)
            with _no_hashing():
                sections = tts.scan_sections(mp3)
        self.assertEqual(
            sections,
            tts.TagSections(
                head_end=full.head_end,
                tail_start=full.tail_start,
                file_size=full.file_size,
                has_id3v2=full.has_id3v2,
                has_id3v1=full.has_id3v1,
                has_ape=full.has_ape,
            ),
        )
        self.assertTrue(sections.has_ape and sections.has_id3v1)


class InspectionDoesNotHashTest(unittest.TestCase):
    """`inspect_album` plans Entry 1B without hashing; apply still hashes."""

    def test_inspect_album_reads_no_audio_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            mp3 = _legacy_track(album)
            with _no_hashing():
                result = ti.inspect_album(album, [mp3], fx.rules(fx.FULL_FIX_RULES))
        (plan,) = result.plans
        assert plan.consistency is not None
        self.assertTrue(plan.consistency.write_tag_version)
        self.assertTrue(result.needs_change)

    def test_apply_still_verifies_audio_by_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp)
            mp3 = _legacy_track(album)
            (plan,) = ti.inspect_album(album, [mp3], fx.rules(fx.FULL_FIX_RULES)).plans
            entry = tr.ManifestTrack("1.mp3", fx.before_for(mp3))
            with _no_hashing(), self.assertRaisesRegex(AssertionError, "hashed"):
                ta.apply_manifest_track(album, entry, plan)


if __name__ == "__main__":  # pragma: no cover - the suite's own entry point
    unittest.main()
