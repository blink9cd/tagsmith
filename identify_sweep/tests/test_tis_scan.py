"""Tests for `tis_scan`: offline MBID consistency scan, pending proposals, and reports."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

_SWEEP_ROOT = Path(__file__).resolve().parents[1]
_ALBUM_TESTS = _SWEEP_ROOT.parent / "album" / "tests"
for _path in (str(_SWEEP_ROOT / "src"), str(_ALBUM_TESTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import tis_located  # noqa: E402, F401 - puts identify, sweep, album, shared libs on path
import ik_models  # noqa: E402
import mp3_fixtures as mf  # noqa: E402
import ti_proposal  # noqa: E402
import tis_report  # noqa: E402
import tis_scan  # noqa: E402
from mutagen.id3 import ID3, TXXX, UFID  # noqa: E402

_ALBUM_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_ALBUM_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
_REC_1 = "11111111-1111-1111-1111-111111111111"
_REC_2 = "22222222-2222-2222-2222-222222222222"


def _write_track(
    album: Path,
    filename: str,
    title: str,
    *,
    artist: str = "Demo Artist",
    album_name: str = "Demo Album",
    track_number: str = "1",
    album_mbid: str | None = None,
    recording_mbid: str | None = None,
) -> Path:
    path = mf.write_mp3(
        album / filename,
        {"TIT2": title, "TPE1": artist, "TALB": album_name, "TRCK": track_number},
        audio=mf.AUDIO_FRAME * 3,
    )
    if album_mbid is not None or recording_mbid is not None:
        id3 = ID3(path, translate=False, load_v1=False)
        if album_mbid is not None:
            id3.add(TXXX(encoding=3, desc="MusicBrainz Album Id", text=[album_mbid]))
        if recording_mbid is not None:
            id3.add(
                UFID(
                    owner="http://musicbrainz.org",
                    data=recording_mbid.encode("ascii"),
                )
            )
        id3.save(path, v2_version=4, v23_sep=None)
    return path


def _save_proposal(
    album: Path,
    mbid: str,
    *,
    auto_pick_mbid: str | None,
    score: float = 0.96,
) -> None:
    cand = ik_models.ReleaseCandidate(
        mbid=mbid,
        title="Demo Album",
        artist="Demo Artist",
        score=score,
        track_count=1,
        tracks=(ik_models.ReleaseTrack(1, 1, "Track 1", "Demo Artist"),),
    )
    proposal = ti_proposal.IdentifyProposal(
        selected_index=0,
        auto_pick_mbid=auto_pick_mbid,
        candidates=(cand,),
        probes=(ik_models.TrackProbe(path="01.mp3", track_number=1),),
    )
    ti_proposal.save_proposal(album, proposal)


class TisScanTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.library = self.root / "Music"
        self.library.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_scan_counts_missing_mbids_and_pending_proposals(self) -> None:
        identified = self.library / "Artist One" / "Identified"
        _write_track(
            identified,
            "01.mp3",
            "One",
            artist="Artist One",
            album_name="Identified",
            album_mbid=_ALBUM_A,
            recording_mbid=_REC_1,
        )
        _write_track(
            identified,
            "02.mp3",
            "Two",
            artist="Artist One",
            album_name="Identified",
            track_number="2",
            album_mbid=_ALBUM_A,
            recording_mbid=_REC_2,
        )

        missing = self.library / "Artist Two" / "Missing"
        _write_track(
            missing, "01.mp3", "One", artist="Artist Two", album_name="Missing"
        )

        inconsistent = self.library / "Artist Three" / "Inconsistent"
        _write_track(
            inconsistent,
            "01.mp3",
            "One",
            artist="Artist Three",
            album_name="Inconsistent",
            album_mbid=_ALBUM_A,
            recording_mbid=_REC_1,
        )
        _write_track(
            inconsistent,
            "02.mp3",
            "Two",
            artist="Artist Three",
            album_name="Inconsistent",
            track_number="2",
            album_mbid=_ALBUM_B,
            recording_mbid=_REC_2,
        )
        _save_proposal(inconsistent, _ALBUM_A, auto_pick_mbid=_ALBUM_A)

        corrupt = self.library / "Artist Four" / "Corrupt"
        _write_track(
            corrupt, "01.mp3", "One", artist="Artist Four", album_name="Corrupt"
        )
        bad_dir = ti_proposal.proposal_dir(corrupt)
        bad_dir.mkdir(parents=True)
        (bad_dir / ti_proposal.PROPOSAL_RECORD).write_text(
            "{not json", encoding="utf-8", newline="\n"
        )

        linked_target = self.library / "Artist Five" / "Real"
        _write_track(
            linked_target, "01.mp3", "One", artist="Artist Five", album_name="Real"
        )
        linked_dir = self.library / "Artist Five" / "Linked"
        linked_dir.mkdir(parents=True)
        _write_track(
            linked_dir, "01.mp3", "One", artist="Artist Five", album_name="Linked"
        )

        empty_dir = self.library / "Artist Six" / "Empty"
        empty_dir.mkdir(parents=True)

        locked = self.library / "Locked"
        locked.mkdir()
        real_iterdir = Path.iterdir
        real_linked_now = tis_scan.ak_sweep_run.linked_now

        def fake_iterdir(path: Path) -> Iterator[Path]:
            if path == locked:
                raise PermissionError(13, "Permission denied", str(path))
            return real_iterdir(path)

        def fake_linked_now(album: Path, library: Path) -> bool:
            if album == linked_dir:
                return True
            return real_linked_now(album, library)

        notices: list[str] = []
        with (
            mock.patch.object(Path, "iterdir", fake_iterdir),
            mock.patch.object(tis_scan.ak_sweep_run, "linked_now", fake_linked_now),
        ):
            scan = tis_scan.scan_library_identify(
                self.library, rules_digest="abc123", notice=notices.append
            )

        self.assertEqual(scan.rules_digest, "abc123")
        self.assertEqual(scan.albums_scanned, 5)
        self.assertEqual(scan.albums_skipped, 1)
        self.assertEqual(scan.identified_albums, ("Artist One/Identified",))
        self.assertEqual(scan.identified_count, 1)
        self.assertEqual(
            scan.missing_mbid_albums,
            (
                "Artist Five/Real",
                "Artist Four/Corrupt",
                "Artist Three/Inconsistent",
                "Artist Two/Missing",
            ),
        )
        self.assertEqual(scan.missing_mbid_count, 4)
        self.assertEqual(scan.pending_count, 2)
        by_album = {p.album: p for p in scan.pending_proposals}
        self.assertEqual(by_album["Artist Three/Inconsistent"].auto_pick_mbid, _ALBUM_A)
        self.assertIsNone(by_album["Artist Three/Inconsistent"].error)
        self.assertIsNotNone(by_album["Artist Four/Corrupt"].error)
        self.assertEqual(len(scan.errors), 2)
        self.assertTrue(any("Locked" in err for err in scan.errors))
        self.assertTrue(any("Artist Six/Empty" in err for err in scan.errors))
        self.assertTrue(any("Artist Five/Linked" in n for n in notices))

        text = tis_report.format_scan_text(scan, prog="tagsmith identify-sweep")
        self.assertIn("Artist Three/Inconsistent", text)
        self.assertIn("Artist Two/Missing", text)
        self.assertIn("Artist Four/Corrupt", text)
        payload = json.loads(tis_report.format_scan_json(scan))
        self.assertEqual(payload["mode"], "scan")
        self.assertEqual(payload["identified_count"], 1)
        self.assertEqual(payload["missing_mbid_count"], 4)
        self.assertEqual(payload["pending_count"], 2)

    def test_scan_handles_clean_library_and_linked_proposal(self) -> None:
        clean = self.library / "Band" / "Clean"
        _write_track(
            clean,
            "01.mp3",
            "One",
            album_mbid=_ALBUM_A,
            recording_mbid=_REC_1,
        )
        empty_prop = ti_proposal.proposal_dir(clean)
        empty_prop.mkdir(parents=True)

        scan = tis_scan.scan_library_identify(self.library)
        self.assertEqual(scan.identified_count, 1)
        self.assertEqual(scan.missing_mbid_count, 0)
        self.assertEqual(scan.pending_count, 0)
        text = tis_report.format_scan_text(scan, prog="tagsmith identify-sweep")
        self.assertIn("no pending proposals", text)

        outside = self.root / "Outside"
        _write_track(outside, "01.mp3", "One")
        _save_proposal(outside, _ALBUM_A, auto_pick_mbid=None)
        notices: list[str] = []
        locked = self.library / "Locked"
        locked.mkdir()
        real_iterdir = Path.iterdir
        real_lexists = tis_scan.os.path.lexists

        def fake_iterdir(path: Path) -> Iterator[Path]:
            if path == locked:
                raise PermissionError(13, "denied", str(path))
            return real_iterdir(path)

        def forbid_proposal_probe(path: object) -> bool:
            if ".proposal" in str(path):
                raise AssertionError(f"probed linked album proposal: {path}")
            return real_lexists(path)  # type: ignore[arg-type]

        with (
            mock.patch.object(Path, "iterdir", fake_iterdir),
            mock.patch.object(tis_scan.ak_sweep_run, "linked_now", return_value=True),
            mock.patch.object(tis_scan.os.path, "lexists", forbid_proposal_probe),
        ):
            skipped = tis_scan.pending_proposals(self.library, notices.append)
        self.assertEqual(skipped, ())
        self.assertTrue(any("Locked" in n for n in notices))
        self.assertTrue(any("reached through a link" in n for n in notices))
        self.assertEqual(tis_scan.pending_proposals(self.library), ())


if __name__ == "__main__":
    unittest.main()
