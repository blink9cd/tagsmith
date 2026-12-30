"""Tests for `ik_probe`: audio probing, ID3 MusicBrainz tags, and MBID consistency."""

from __future__ import annotations

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from mutagen.id3 import ID3, TXXX, UFID

_KIT_ROOT = Path(__file__).resolve().parents[1]
sys.path += [] if str(_KIT_ROOT) in sys.path else [str(_KIT_ROOT)]

import identify_kit  # noqa: E402 - import follows sys.path bootstrap

ik_models = identify_kit.ik_models
ik_probe = identify_kit.ik_probe

_ALBUM_ID = "11111111-1111-1111-1111-111111111111"
_ALBUM_ID_OTHER = "22222222-2222-2222-2222-222222222222"
_REC_ID_1 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_REC_ID_2 = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"


class ProbeAlbumTest(unittest.TestCase):
    """Tests for `probe_album` including real ID3 MBID extraction."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_invalid_album_dir_raises(self) -> None:
        with self.assertRaises(FileNotFoundError):
            ik_probe.probe_album(self.root / "missing")
        regular = self.root / "file.txt"
        regular.write_bytes(b"hi")
        with self.assertRaises(NotADirectoryError):
            ik_probe.probe_album(regular)

    def test_reads_ufid_and_txxx_mbids_from_mp3(self) -> None:
        album = self.root / "album"
        album.mkdir()
        mp3_path = album / "01.mp3"
        mp3_path.write_bytes(b"")
        tags = ID3()
        tags.add(UFID(owner="http://musicbrainz.org", data=_REC_ID_1.upper().encode()))
        tags.add(
            TXXX(encoding=3, desc="MusicBrainz Album Id", text=[_ALBUM_ID.upper()])
        )
        tags.save(mp3_path)

        fake_audio = types.SimpleNamespace(
            info=types.SimpleNamespace(length=192.5),
            tags={
                "albumartist": ["Band"],
                "album": ["Record"],
                "title": ["Song"],
                "tracknumber": ["1/10"],
                "discnumber": ["1/2"],
            },
        )
        with mock.patch.object(ik_probe.mutagen, "File", return_value=fake_audio):
            probes = ik_probe.probe_album(album)

        self.assertEqual(len(probes), 1)
        self.assertEqual(probes[0].path, "01.mp3")
        self.assertEqual(probes[0].duration_seconds, 192.5)
        self.assertEqual(probes[0].artist, "Band")
        self.assertEqual(probes[0].album, "Record")
        self.assertEqual(probes[0].title, "Song")
        self.assertEqual(probes[0].track_number, 1)
        self.assertEqual(probes[0].disc_number, 1)
        self.assertEqual(probes[0].mb_album_id, _ALBUM_ID)
        self.assertEqual(probes[0].mb_recording_id, _REC_ID_1)

    def test_reads_easy_mbids_for_non_mp3_and_respects_extensions(self) -> None:
        album = self.root / "album"
        album.mkdir()
        (album / ".hidden").mkdir()
        (album / ".hidden" / "00.flac").write_bytes(b"")
        (album / "01.flac").write_bytes(b"")
        (album / "02.mp3").write_bytes(b"")
        (album / "cover.jpg").write_bytes(b"")

        fake_audio = types.SimpleNamespace(
            info=types.SimpleNamespace(length=200.0),
            tags={
                "artist": "Solo",
                "musicbrainz_albumid": [_ALBUM_ID.upper()],
                "musicbrainz_trackid": [_REC_ID_2.upper()],
            },
        )
        with mock.patch.object(ik_probe.mutagen, "File", return_value=fake_audio):
            probes = ik_probe.probe_album(album, extensions=frozenset({".FLAC"}))

        self.assertEqual([p.path for p in probes], ["01.flac"])
        self.assertEqual(probes[0].artist, "Solo")
        self.assertEqual(probes[0].mb_album_id, _ALBUM_ID)
        self.assertEqual(probes[0].mb_recording_id, _REC_ID_2)

    def test_fails_softly_when_mutagen_or_id3_errors(self) -> None:
        album = self.root / "album"
        album.mkdir()
        (album / "01.mp3").write_bytes(b"not-an-mp3")
        (album / "02.mp3").write_bytes(b"not-an-mp3")

        with mock.patch.object(ik_probe.mutagen, "File", return_value=None):
            probes_none = ik_probe.probe_album(album)
        self.assertEqual(probes_none[0], ik_models.TrackProbe(path="01.mp3"))

        with mock.patch.object(ik_probe.mutagen, "File", side_effect=OSError("boom")):
            probes_err = ik_probe.probe_album(album)
        self.assertEqual(probes_err[0], ik_models.TrackProbe(path="01.mp3"))

        fake_audio = types.SimpleNamespace(
            info=types.SimpleNamespace(length=0),
            tags=None,
        )
        with mock.patch.object(ik_probe.mutagen, "File", return_value=fake_audio):
            probes_no_id3 = ik_probe.probe_album(album)
        self.assertIsNone(probes_no_id3[0].duration_seconds)
        self.assertEqual(probes_no_id3[0].mb_album_id, "")
        self.assertEqual(probes_no_id3[0].mb_recording_id, "")

        # Empty ID3 tag (header present, no MusicBrainz frames).
        empty_id3 = ID3()
        empty_id3.save(album / "01.mp3")
        with mock.patch.object(ik_probe.mutagen, "File", return_value=fake_audio):
            probes_empty_id3 = ik_probe.probe_album(album)
        self.assertEqual(probes_empty_id3[0].mb_album_id, "")
        self.assertEqual(probes_empty_id3[0].mb_recording_id, "")

    def test_parse_helpers_edge_cases(self) -> None:
        self.assertEqual(ik_probe._parse_int_tag("03/12"), 3)
        self.assertIsNone(ik_probe._parse_int_tag("abc"))
        self.assertIsNone(ik_probe._parse_int_tag("\u0663"))
        self.assertEqual(ik_probe._first_tag(None, "artist"), "")
        self.assertEqual(ik_probe._first_tag({"artist": []}, "artist"), "")


class ConsistentMbidsTest(unittest.TestCase):
    """Tests for `album_has_consistent_mbids`."""

    def test_empty_missing_and_mismatched_return_false(self) -> None:
        self.assertFalse(ik_probe.album_has_consistent_mbids([]))
        self.assertFalse(
            ik_probe.album_has_consistent_mbids(
                [ik_models.TrackProbe(path="01.mp3", mb_album_id=_ALBUM_ID)]
            )
        )
        self.assertFalse(
            ik_probe.album_has_consistent_mbids(
                [ik_models.TrackProbe(path="01.mp3", mb_recording_id=_REC_ID_1)]
            )
        )
        self.assertFalse(
            ik_probe.album_has_consistent_mbids(
                [
                    ik_models.TrackProbe(
                        path="01.mp3",
                        mb_album_id=_ALBUM_ID,
                        mb_recording_id=_REC_ID_1,
                    ),
                    ik_models.TrackProbe(
                        path="02.mp3",
                        mb_album_id=_ALBUM_ID_OTHER,
                        mb_recording_id=_REC_ID_2,
                    ),
                ]
            )
        )

    def test_matching_album_ids_and_present_recording_ids_return_true(self) -> None:
        self.assertTrue(
            ik_probe.album_has_consistent_mbids(
                [
                    ik_models.TrackProbe(
                        path="01.mp3",
                        mb_album_id=_ALBUM_ID.upper(),
                        mb_recording_id=_REC_ID_1,
                    ),
                    ik_models.TrackProbe(
                        path="02.mp3",
                        mb_album_id=_ALBUM_ID,
                        mb_recording_id=_REC_ID_2,
                    ),
                ]
            )
        )


if __name__ == "__main__":  # pragma: no cover - direct test entry point
    unittest.main()
