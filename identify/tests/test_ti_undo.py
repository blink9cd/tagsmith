"""Tests for `ti_undo`: lossless byte-exact restore and 3-half peer guard."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

_IDENTIFY_ROOT = Path(__file__).resolve().parents[1]
_ALBUM_TESTS = _IDENTIFY_ROOT.parent / "album" / "tests"
for _path in (str(_ALBUM_TESTS), str(_IDENTIFY_ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import ti_located  # noqa: E402, F401 - puts album/src and shared libs on sys.path
import ik_models  # noqa: E402
import mp3_fixtures as mf  # noqa: E402
import run_lock  # noqa: E402
import ti_apply  # noqa: E402
import ti_config  # noqa: E402
import ti_proposal  # noqa: E402
import ti_undo  # noqa: E402
import ts_backup  # noqa: E402
import ts_layout  # noqa: E402
import ts_manifest  # noqa: E402
import ts_records  # noqa: E402
import ts_rules  # noqa: E402
from ts_errors import PeerRunNewerError  # noqa: E402

_T0 = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
_T1 = _T0 + timedelta(seconds=10)


def _release() -> ik_models.ReleaseCandidate:
    return ik_models.ReleaseCandidate(
        mbid="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        title="Restored Album",
        artist="Restored Artist",
        date="2023-01-01",
        country="US",
        media_format="CD",
        status="Official",
        track_count=2,
        disc_count=1,
        score=0.95,
        tracks=(
            ik_models.ReleaseTrack(
                position=1,
                disc_number=1,
                title="First",
                artist="Restored Artist",
                recording_id="11111111-1111-1111-1111-111111111111",
                track_id="22222222-2222-2222-2222-222222222222",
            ),
            ik_models.ReleaseTrack(
                position=2,
                disc_number=1,
                title="Second",
                artist="Restored Artist",
                recording_id="33333333-3333-3333-3333-333333333333",
                track_id="44444444-4444-4444-4444-444444444444",
            ),
        ),
    )


def _make_pending_peer(album: Path, track: Path, layout: object, when: datetime) -> str:
    run_dir, manifest = ts_backup.back_up_tracks(
        album,
        [track],
        frozenset([track]),
        "0" * 64,
        when,
        layout=layout,  # type: ignore[arg-type]
    )
    complete = ts_records.Manifest(
        run_id=manifest.run_id,
        state=ts_records.RunState.COMPLETE,
        rules_digest=manifest.rules_digest,
        tracks=manifest.tracks,
    )
    ts_manifest.write_manifest(run_dir, complete)
    return run_dir.name


class TiUndoTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.album = Path(self._tmp.name) / "Album"
        self.album.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _apply(
        self,
        *,
        rename: bool = False,
        when: datetime = _T0,
    ) -> ti_apply.IdentifyApplyReport:
        rel = _release()
        ti_proposal.save_proposal(
            self.album,
            ti_proposal.build_proposal(
                self.album,
                ik_models.IdentifyResult(
                    probes=(
                        ik_models.TrackProbe(path="01.mp3", track_number=1),
                        ik_models.TrackProbe(path="02.mp3", track_number=2),
                    ),
                    candidates=(rel,),
                ),
            ),
        )
        rules = (
            ts_rules.parse_rules("schema = 1\n\n[consistency]\nrename_tracks = true\n")
            if rename
            else ts_rules.default_rules()
        )
        return ti_apply.apply_release(
            self.album,
            rules=rules,
            settings=ti_config.IdentifySettings(),
            wiring=ti_apply.ApplyWiring(
                acquire_lock=run_lock.acquire, now=lambda: when
            ),
            dry_run=False,
        )

    def test_undo_restores_byte_exact_and_refuses_newer_peer_half(self) -> None:
        ape = mf.ape_tail([("MP3GAIN_UNDO", b"+001,+001,N")])
        t1 = mf.write_mp3(
            self.album / "01.mp3",
            {"TIT2": "Original 1", "TPE1": "Orig Artist", "TRCK": "1/2"},
            tail=ape,
            v2_version=3,
        )
        t2 = mf.write_mp3(
            self.album / "02.mp3",
            {"TIT2": "Original 2", "TPE1": "Orig Artist", "TRCK": "2/2"},
            tail=mf.id3v1_tail("Orig 2"),
            v2_version=3,
        )
        orig_1 = t1.read_bytes()
        orig_2 = t2.read_bytes()

        applied = self._apply(when=_T0)
        assert applied.run_id is not None
        self.assertNotEqual(t1.read_bytes(), orig_1)
        self.assertNotEqual(t2.read_bytes(), orig_2)

        # Newer pending .tagsmith/ run blocks identify undo.
        tag_run = _make_pending_peer(self.album, t1, ts_layout.TAGSMITH_LAYOUT, _T1)
        with self.assertRaises(PeerRunNewerError) as caught:
            ti_undo.undo_identify(self.album, applied.run_id, run_lock.acquire)
        self.assertIn(tag_run, str(caught.exception))

        # Mark tag run undone, add newer pending .tagsmith-art/ run -> still blocks.
        tag_dir = self.album / ".tagsmith" / tag_run
        tag_m = ts_manifest.read_manifest(tag_dir)
        ts_manifest.write_manifest(
            tag_dir,
            ts_records.Manifest(
                run_id=tag_m.run_id,
                state=ts_records.RunState.UNDONE,
                rules_digest=tag_m.rules_digest,
                tracks=tag_m.tracks,
            ),
        )
        art_run = _make_pending_peer(
            self.album, t1, ts_layout.ART_PEER_LAYOUT, _T1 + timedelta(seconds=5)
        )
        with self.assertRaises(PeerRunNewerError) as caught:
            ti_undo.undo_identify(self.album, applied.run_id, run_lock.acquire)
        self.assertIn(art_run, str(caught.exception))

        # Mark art run undone -> undo proceeds and restores byte-for-byte.
        art_dir = self.album / ".tagsmith-art" / art_run
        art_m = ts_manifest.read_manifest(art_dir)
        ts_manifest.write_manifest(
            art_dir,
            ts_records.Manifest(
                run_id=art_m.run_id,
                state=ts_records.RunState.UNDONE,
                rules_digest=art_m.rules_digest,
                tracks=art_m.tracks,
            ),
        )
        announced: list[str] = []
        undone = ti_undo.undo_identify(
            self.album,
            None,
            run_lock.acquire,
            pending=True,
            announce=announced.append,
        )
        self.assertEqual(announced, [applied.run_id])
        self.assertFalse(undone.has_errors)
        self.assertEqual(undone.undone_count, 2)
        self.assertEqual(t1.read_bytes(), orig_1)
        self.assertEqual(t2.read_bytes(), orig_2)

    def test_undo_restores_renamed_track_and_holds_externally_edited_track(
        self,
    ) -> None:
        t1 = mf.write_mp3(self.album / "01.mp3", {"TIT2": "Old 1", "TRCK": "1/2"})
        mf.write_mp3(self.album / "02.mp3", {"TIT2": "Old 2", "TRCK": "2/2"})
        orig_1 = t1.read_bytes()

        applied = self._apply(rename=True, when=_T0)
        assert applied.run_id is not None
        renamed_1 = self.album / "01 - Restored Artist - First.mp3"
        renamed_2 = self.album / "02 - Restored Artist - Second.mp3"
        self.assertTrue(renamed_1.is_file())
        self.assertTrue(renamed_2.is_file())

        # Externally edit track 2's tag (preserving audio).
        from mutagen.id3 import ID3, TIT2

        id3 = ID3(renamed_2)
        id3.add(TIT2(encoding=3, text=["Hand Edited"]))
        id3.save(renamed_2, v2_version=4)

        undone = ti_undo.undo_identify(self.album, applied.run_id, run_lock.acquire)
        self.assertTrue(undone.has_errors)
        self.assertEqual(undone.undone_count, 1)
        self.assertEqual(undone.error_count, 1)
        self.assertTrue(t1.is_file())
        self.assertEqual(t1.read_bytes(), orig_1)
        # Externally edited track 2 stayed untouched.
        self.assertTrue(renamed_2.is_file())
        self.assertEqual(mf.text_of(renamed_2, "TIT2"), ["Hand Edited"])

    def test_undo_identify_refuses_when_newer_genre_run_pending(self) -> None:
        import ts_errors

        mf.write_mp3(self.album / "01.mp3", {"TIT2": "Old 1", "TRCK": "1/2"})
        mf.write_mp3(self.album / "02.mp3", {"TIT2": "Old 2", "TRCK": "2/2"})
        applied = self._apply(rename=False, when=_T0)
        assert applied.run_id is not None
        genre_run = self.album / ".tagsmith-health" / "genres" / "20991231T235959Z"
        genre_run.mkdir(parents=True)
        (genre_run / "manifest.json").write_text(
            '{"state": "applied", "tracks": []}\n', encoding="utf-8", newline="\n"
        )
        with self.assertRaises(ts_errors.PeerRunNewerError) as stop:
            ti_undo.undo_identify(self.album, applied.run_id, run_lock.acquire)
        self.assertIn(".tagsmith-health/genres", str(stop.exception))
