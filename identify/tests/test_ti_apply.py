"""Tests for `ti_apply`: ID3v2.4 writes, Picard MBIDs, APEv2 preservation, and refusals."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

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
import ti_frames  # noqa: E402
import ti_proposal  # noqa: E402
import ts_fields  # noqa: E402
import ts_hashes  # noqa: E402
import ts_rules  # noqa: E402
import ts_tag_slice  # noqa: E402
from mutagen.id3 import ID3  # noqa: E402
from ts_errors import ConfigError, TagsmithError  # noqa: E402
from ts_records import ManifestTrack, OutcomeStatus, TrackOutcome  # noqa: E402

_NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
_RENAME_RULES = "schema = 1\n\n[consistency]\nrename_tracks = true\n"


def _sample_release(
    track_count: int = 2, *, genre: str = "Electronic", is_compilation: bool = True
) -> ik_models.ReleaseCandidate:
    tracks = tuple(
        ik_models.ReleaseTrack(
            position=idx,
            disc_number=1,
            title=f"Track {idx}",
            artist=f"Artist {idx}",
            duration_seconds=180.0,
            recording_id=f"{idx:08d}-1111-1111-1111-111111111111",
            track_id=f"{idx:08d}-2222-2222-2222-222222222222",
            artist_id=f"{idx:08d}-3333-3333-3333-333333333333",
            artist_sort=f"Artist Sort {idx}",
        )
        for idx in range(1, track_count + 1)
    )
    return ik_models.ReleaseCandidate(
        mbid="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
        title="Sample Album",
        artist="Various Artists" if is_compilation else "Main Artist",
        date="2024-05-01",
        country="US",
        media_format="CD",
        status="Official",
        track_count=track_count,
        disc_count=1,
        tracks=tracks,
        score=0.95,
        release_group_id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
        artist_id="cccccccc-cccc-cccc-cccc-cccccccccccc",
        album_artist_id="dddddddd-dddd-dddd-dddd-dddddddddddd",
        album_artist_sort="Various Artists" if is_compilation else "Artist, Main",
        genre=genre,
        is_compilation=is_compilation,
    )


class TiApplyTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.album = Path(self._tmp.name) / "Album"
        self.album.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _wiring(self, fetch_fn: object | None = None) -> ti_apply.ApplyWiring:
        return ti_apply.ApplyWiring(run_lock.acquire, lambda: _NOW, fetch_fn=fetch_fn)  # type: ignore[arg-type]

    def _apply(
        self,
        *,
        rules: ts_rules.Rules | None = None,
        settings: ti_config.IdentifySettings | None = None,
        dry_run: bool = False,
        mbid: str | None = None,
        candidate_index: int | None = None,
        fetch_fn: object | None = None,
    ) -> ti_apply.IdentifyApplyReport:
        return ti_apply.apply_release(
            self.album,
            rules=rules or ts_rules.default_rules(),
            settings=settings or ti_config.IdentifySettings(),
            wiring=self._wiring(fetch_fn=fetch_fn),
            dry_run=dry_run,
            mbid=mbid,
            candidate_index=candidate_index,
        )

    def _save(
        self, rel: ik_models.ReleaseCandidate, paths: tuple[str, ...]
    ) -> ti_proposal.IdentifyProposal:
        probes = tuple(
            ik_models.TrackProbe(path=p, track_number=i)
            for i, p in enumerate(paths, start=1)
        )
        prop = ti_proposal.build_proposal(
            self.album, ik_models.IdentifyResult(probes=probes, candidates=(rel,))
        )
        ti_proposal.save_proposal(self.album, prop)
        return prop

    def test_apply_refuses_track_count_mismatch(self) -> None:
        t1 = mf.write_mp3(self.album / "01.mp3", {"TIT2": "One", "TRCK": "1"})
        t2 = mf.write_mp3(self.album / "02.mp3", {"TIT2": "Two", "TRCK": "2"})
        before = (t1.read_bytes(), t2.read_bytes())
        self._save(_sample_release(track_count=3), ("01.mp3", "02.mp3"))

        report = self._apply()
        self.assertIn("track count mismatch", report.refusal or "")
        self.assertIsNone(report.run_id)
        self.assertEqual((t1.read_bytes(), t2.read_bytes()), before)
        run_dirs = [
            p
            for p in (self.album / ".tagsmith-identify").iterdir()
            if p.name != ".proposal"
        ]
        self.assertEqual(run_dirs, [])

    def test_apply_writes_id3v24_picard_mbids_and_preserves_mp3gain_apev2(self) -> None:
        ape = mf.ape_tail(
            [
                ("MP3GAIN_UNDO", b"+003,+003,N"),
                ("MP3GAIN_MINMAX", b"080,190"),
                ("REPLAYGAIN_ALBUM_GAIN", b"-6.42 dB"),
                ("REPLAYGAIN_TRACK_GAIN", b"-5.10 dB"),
            ]
        )
        t1 = mf.write_mp3(
            self.album / "01.mp3",
            {
                "TIT2": "Old One",
                "TPE1": "Old Artist",
                "TALB": "Old Album",
                "TRCK": "1/2",
                "TCON": "Ambient",
                "TSOA": "Keep Album Sort",
                "TSOT": "Keep Title Sort",
            },
            tail=ape,
            v2_version=3,
        )
        t2 = mf.write_mp3(
            self.album / "02.mp3",
            {
                "TIT2": "Old Two",
                "TPE1": "Old Artist",
                "TALB": "Old Album",
                "TRCK": "2/2",
            },
            tail=ape,
            v2_version=3,
        )
        audio_before = tuple(ts_tag_slice.slice_mp3(p).audio_sha256 for p in (t1, t2))
        rel = _sample_release(track_count=2, genre="Electronic", is_compilation=True)
        self._save(rel, ("01.mp3", "02.mp3"))

        report = self._apply(
            settings=ti_config.IdentifySettings(
                genre_policy="keep_existing", write_musicbrainz_ids=True
            )
        )
        self.assertIsNone(report.refusal)
        self.assertFalse(report.has_errors)
        self.assertTrue(report.proposal_cleared)
        self.assertFalse(ti_proposal.proposal_dir(self.album).exists())

        id3_1 = ID3(t1, translate=False, load_v1=False)
        self.assertEqual(id3_1.version[:2], (2, 4))
        self.assertEqual(id3_1["TIT2"].text, ["Track 1"])
        self.assertEqual(id3_1["TPE1"].text, ["Artist 1"])
        self.assertEqual(id3_1["TPE2"].text, ["Various Artists"])
        self.assertEqual(id3_1["TALB"].text, ["Sample Album"])
        self.assertEqual(id3_1["TRCK"].text, ["1/2"])
        self.assertEqual(id3_1["TPOS"].text, ["1/1"])
        self.assertEqual([str(v) for v in id3_1["TDRC"].text], ["2024-05-01"])
        self.assertEqual(id3_1["TCMP"].text, ["1"])
        self.assertEqual(id3_1["TSOP"].text, ["Artist Sort 1"])
        self.assertEqual(id3_1["TSO2"].text, ["Various Artists"])
        self.assertEqual(id3_1["TSOA"].text, ["Keep Album Sort"])
        self.assertEqual(id3_1["TSOT"].text, ["Keep Title Sort"])
        self.assertEqual(id3_1["TCON"].text, ["Ambient"])
        self.assertEqual(
            ID3(t2, translate=False, load_v1=False)["TCON"].text, ["Electronic"]
        )

        keys = {ts_fields.canonical_frame_key(k, v) for k, v in id3_1.items()}
        self.assertTrue(ts_fields.PICARD_MBID_KEYS.issubset(keys))
        self.assertEqual(
            id3_1["UFID:http://musicbrainz.org"].data,
            b"00000001-1111-1111-1111-111111111111",
        )
        for path, expected_audio in zip((t1, t2), audio_before, strict=True):
            sliced = ts_tag_slice.slice_mp3(path)
            self.assertEqual(sliced.audio_sha256, expected_audio)
            self.assertEqual(ts_tag_slice.read_tail_bytes(path, sliced), ape)

        assert report.run_id is not None
        run_dir = self.album / ".tagsmith-identify" / report.run_id
        for name in ("manifest.json", "track-hashes.json", "tags"):
            self.assertTrue((run_dir / name).exists())

    def test_apply_genre_policy_and_rename_tracks_collision_refusal(self) -> None:
        t1 = mf.write_mp3(
            self.album / "track_a.mp3",
            {"TIT2": "Old", "TCON": "Rock", "TRCK": "1/2"},
        )
        t2_name = "01 - Artist 1 - Track 1.mp3"
        t2 = mf.write_mp3(
            self.album / t2_name, {"TIT2": "Old", "TCON": "Jazz", "TRCK": "2/2"}
        )
        self._save(
            _sample_release(track_count=2, genre="Synthwave", is_compilation=False),
            ("track_a.mp3", t2_name),
        )
        report = self._apply(
            rules=ts_rules.parse_rules(_RENAME_RULES),
            settings=ti_config.IdentifySettings(
                genre_policy="musicbrainz", write_musicbrainz_ids=False
            ),
        )
        self.assertIsNone(report.refusal)
        self.assertFalse(report.has_errors)
        self.assertTrue(t1.is_file())
        self.assertFalse(t2.exists())
        self.assertTrue((self.album / "02 - Artist 2 - Track 2.mp3").is_file())
        self.assertTrue(
            any("refused" in c for c in dict(report.outcomes)["track_a.mp3"].changes)
        )
        self.assertEqual(mf.text_of(t1, "TCON"), ["Synthwave"])
        self.assertIsNone(mf.text_of(t1, "TCMP"))
        self.assertNotIn(
            "UFID:http://musicbrainz.org", ID3(t1, translate=False, load_v1=False)
        )
        self.assertEqual(report.renamed, ((t2_name, "02 - Artist 2 - Track 2.mp3"),))

    def test_apply_dry_run_and_mbid_fetch(self) -> None:
        t1 = mf.write_mp3(self.album / "01.mp3", {"TIT2": "Old", "TRCK": "1"})
        t1_bytes = t1.read_bytes()
        rel = _sample_release(track_count=1, is_compilation=False)
        payload = json.dumps(
            {
                "id": rel.mbid,
                "title": rel.title,
                "date": rel.date,
                "country": rel.country,
                "status": rel.status,
                "artist-credit": [
                    {
                        "name": "Main Artist",
                        "artist": {
                            "id": rel.artist_id,
                            "name": "Main Artist",
                            "sort-name": "Artist, Main",
                        },
                    }
                ],
                "release-group": {
                    "id": rel.release_group_id,
                    "primary-type": "Album",
                    "secondary-types": [],
                },
                "genres": [{"name": "electronic", "count": 5}],
                "media": [
                    {
                        "position": 1,
                        "format": "CD",
                        "tracks": [
                            {
                                "position": 1,
                                "id": rel.tracks[0].track_id,
                                "title": "Track 1",
                                "length": 180000,
                                "recording": {
                                    "id": rel.tracks[0].recording_id,
                                    "title": "Track 1",
                                    "length": 180000,
                                },
                                "artist-credit": [
                                    {
                                        "name": "Artist 1",
                                        "artist": {
                                            "id": rel.tracks[0].artist_id,
                                            "name": "Artist 1",
                                            "sort-name": "Artist Sort 1",
                                        },
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ).encode("utf-8")
        report = self._apply(
            dry_run=True, mbid=rel.mbid, fetch_fn=lambda _u, _t, _h: payload
        )
        self.assertTrue(report.dry_run)
        self.assertIsNone(report.run_id)
        self.assertEqual(t1.read_bytes(), t1_bytes)
        self.assertFalse((self.album / ".tagsmith-identify").exists())
        self.assertEqual(len(report.outcomes), 1)

    def test_apply_edge_cases_and_error_guards(self) -> None:
        t1 = mf.write_mp3(
            self.album / "01.mp3", {"TIT2": "Old", "TRCK": "1/1", "TCMP": "1"}
        )
        rel = _sample_release(track_count=1, is_compilation=False)
        rename_rules = ts_rules.parse_rules(_RENAME_RULES)
        with self.assertRaises(TagsmithError):
            self._apply()
        with self.assertRaises(TagsmithError):
            self._apply(mbid="not-a-uuid")
        prop = self._save(rel, ("01.mp3",))
        with self.assertRaises(ConfigError):
            self._apply(candidate_index=5)

        self.assertIn(
            "error",
            ti_apply._describe(
                ManifestTrack("a", None, TrackOutcome(OutcomeStatus.ERROR))
            ),
        )
        self.assertEqual(
            ti_apply._describe(
                ManifestTrack("a", None, TrackOutcome(OutcomeStatus.UNCHANGED))
            ),
            "unchanged",
        )
        empty_rel = ik_models.ReleaseCandidate(
            rel.mbid, "A", "???", tracks=(ik_models.ReleaseTrack(1, 1, "???", "???"),)
        )
        ctx_empty = ti_frames.FrameContext(
            empty_rel, {1: 1}, 1, rename_rules, ti_config.IdentifySettings()
        )
        self.assertIsNone(
            ti_frames.planned_rename("01.mp3", ctx_empty, empty_rel.tracks[0])[0]
        )
        long_rel = ik_models.ReleaseCandidate(
            rel.mbid,
            "A",
            "X" * 200,
            tracks=(ik_models.ReleaseTrack(1, 1, "Y" * 200, "X" * 200),),
        )
        ctx_long = ti_frames.FrameContext(
            long_rel, {1: 1}, 1, rename_rules, ti_config.IdentifySettings()
        )
        self.assertIn(
            "max byte length",
            ti_frames.planned_rename("01.mp3", ctx_long, long_rel.tracks[0])[1] or "",
        )
        no_rec = ik_models.ReleaseTrack(1, 1, "T", "A")
        id3_blank = ID3()
        ti_frames._set_mbids(id3_blank, rel, no_rec, [])
        self.assertNotIn("UFID:http://musicbrainz.org", id3_blank)

        self.assertTrue(self._apply(rules=rename_rules, dry_run=True).renamed)
        with mock.patch.object(
            ti_frames, "planned_rename", return_value=(None, "skip")
        ):
            self.assertIn(
                "skip",
                self._apply(rules=rename_rules, dry_run=True).outcomes[0][1].changes,
            )

        self.assertIsNone(self._apply().refusal)
        self.assertIsNone(mf.text_of(t1, "TCMP"))
        ti_proposal.save_proposal(self.album, prop)
        self.assertEqual(self._apply().outcomes[0][1].status, OutcomeStatus.UNCHANGED)

        ti_proposal.save_proposal(self.album, prop)
        with mock.patch.object(
            ts_hashes, "start_record", side_effect=ts_hashes.HashRecordError("disk")
        ):
            self.assertEqual(self._apply().record_error, "disk")
        with mock.patch.object(
            ti_apply, "_write_one_track", side_effect=ts_hashes.HashRecordError("h")
        ):
            self.assertEqual(self._apply().record_error, "h")
        mf.write_mp3(self.album / "01.mp3", {"TIT2": "Old", "TRCK": "1/1"})
        with mock.patch.object(
            ti_apply.ts_apply, "copy_to_temp", side_effect=OSError("io")
        ):
            self.assertTrue(self._apply().has_errors)
        with mock.patch.object(
            ti_apply.ts_apply, "verify_audio", side_effect=RuntimeError("bad")
        ):
            rep_err = self._apply()
            self.assertTrue(rep_err.has_errors and not rep_err.proposal_cleared)
        with mock.patch.object(
            ti_apply, "_apply_one_entry", side_effect=KeyboardInterrupt
        ):
            self.assertTrue(self._apply().interrupted)

        entry_done = ManifestTrack(
            "01.mp3", None, TrackOutcome(OutcomeStatus.UNCHANGED)
        )
        self.assertIs(
            ti_apply._apply_one_entry(
                self.album, self.album, {}, entry_done, ctx_empty, empty_rel.tracks[0]
            ),
            entry_done,
        )
        real_sync = ti_apply.ak_files.sync_folder
        sync_calls = 0

        def fail_rename_sync(folder: Path) -> None:
            nonlocal sync_calls
            if folder == self.album:
                sync_calls += 1
                if sync_calls >= 2:
                    raise OSError("ro")
            real_sync(folder)

        mf.write_mp3(self.album / "01.mp3", {"TIT2": "Old", "TRCK": "1/1"})
        ti_proposal.save_proposal(self.album, prop)
        with mock.patch.object(
            ti_apply.ak_files, "sync_folder", side_effect=fail_rename_sync
        ):
            rep_sync = self._apply(rules=rename_rules)
            self.assertTrue(
                any("folder sync failed" in c for c in rep_sync.outcomes[0][1].changes)
            )
        mf.write_mp3(
            self.album / "01 - Artist 1 - Track 1.mp3", {"TIT2": "Old", "TRCK": "1/1"}
        )
        ti_proposal.save_proposal(self.album, prop)
        with mock.patch.object(
            ti_apply.ak_recorder.RunRecorder, "record", return_value=True
        ):
            self.assertIsNotNone(self._apply().run_id)
