"""Tests for `ti_proposal`: atomic persistence, alignment, and per-track diffs."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_IDENTIFY_ROOT = Path(__file__).resolve().parents[1]
_ALBUM_TESTS = _IDENTIFY_ROOT.parent / "album" / "tests"
for _path in (str(_ALBUM_TESTS), str(_IDENTIFY_ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import ti_located  # noqa: E402, F401 - puts album/src and shared libs on sys.path
import ik_models  # noqa: E402
import mp3_fixtures as mf  # noqa: E402
import ti_proposal  # noqa: E402
from ts_errors import ConfigError  # noqa: E402


def _make_release(
    mbid: str, title: str, score: float, genre: str = "Electronic"
) -> ik_models.ReleaseCandidate:
    return ik_models.ReleaseCandidate(
        mbid=mbid,
        title=title,
        artist="Daft Punk",
        date="2001-03-12",
        country="FR",
        media_format="CD",
        status="Official",
        track_count=2,
        disc_count=1,
        score=score,
        genre=genre,
        tracks=(
            ik_models.ReleaseTrack(
                position=1,
                disc_number=1,
                title="One More Time",
                artist="Daft Punk",
                duration_seconds=320.0,
                recording_id="11111111-1111-1111-1111-111111111111",
                track_id="22222222-2222-2222-2222-222222222222",
            ),
            ik_models.ReleaseTrack(
                position=2,
                disc_number=1,
                title="Aerodynamic",
                artist="Daft Punk",
                duration_seconds=212.0,
                recording_id="33333333-3333-3333-3333-333333333333",
                track_id="44444444-4444-4444-4444-444444444444",
            ),
        ),
    )


class TiProposalTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.album = Path(self._tmp.name) / "Album"
        self.album.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_proposal_preselects_top_candidate_and_computes_track_diffs(self) -> None:
        mf.write_mp3(
            self.album / "b.mp3",
            {
                "TIT2": "Old Two",
                "TPE1": "Old Artist",
                "TALB": "Old Album",
                "TRCK": "2/2",
                "TPOS": "1/1",
                "TDRC": "2000",
                "TCON": "House",
            },
        )
        mf.write_mp3(
            self.album / "a.mp3",
            {
                "TIT2": "Old One",
                "TPE1": "Old Artist",
                "TALB": "Old Album",
                "TRCK": "1/2",
                "TDRC": "2000",
            },
        )
        probes = (
            ik_models.TrackProbe(
                path="a.mp3",
                artist="Old Artist",
                album="Old Album",
                title="Old One",
                track_number=1,
                disc_number=None,
            ),
            ik_models.TrackProbe(
                path="b.mp3",
                artist="Old Artist",
                album="Old Album",
                title="Old Two",
                track_number=2,
                disc_number=1,
            ),
        )
        top = _make_release("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "Discovery", 0.94)
        runner_up = _make_release(
            "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "Discovery (JP)", 0.80
        )
        result = ik_models.IdentifyResult(
            probes=probes,
            candidates=(top, runner_up),
            auto_pick=top,
            degraded_reason="no AcoustID API key configured",
        )

        proposal = ti_proposal.build_proposal(
            self.album, result, genre_policy="keep_existing"
        )
        self.assertEqual(proposal.selected_index, 0)
        self.assertEqual(proposal.auto_pick_mbid, top.mbid)
        self.assertEqual(proposal.degraded_reason, "no AcoustID API key configured")
        self.assertEqual(len(proposal.diffs), 2)

        by_path = {diff.path: diff for diff in proposal.diffs}
        self.assertEqual(by_path["a.mp3"].title_before, "Old One")
        self.assertEqual(by_path["a.mp3"].title_after, "One More Time")
        self.assertEqual(by_path["a.mp3"].album_after, "Discovery")
        self.assertEqual(by_path["a.mp3"].track_number_after, "1/2")
        self.assertEqual(by_path["a.mp3"].disc_number_after, "1/1")
        self.assertEqual(by_path["a.mp3"].date_before, "2000")
        self.assertEqual(by_path["a.mp3"].date_after, "2001-03-12")
        # Track a has no genre so keep_existing fills Electronic; track b keeps House.
        self.assertEqual(by_path["a.mp3"].genre_before, "")
        self.assertEqual(by_path["a.mp3"].genre_after, "Electronic")
        self.assertEqual(by_path["b.mp3"].genre_before, "House")
        self.assertEqual(by_path["b.mp3"].genre_after, "House")

        saved_path = ti_proposal.save_proposal(self.album, proposal)
        self.assertEqual(
            saved_path,
            self.album / ".tagsmith-identify" / ".proposal" / "proposal.json",
        )
        reloaded = ti_proposal.load_proposal(self.album)
        self.assertEqual(reloaded, proposal)
        assert reloaded is not None
        self.assertEqual(reloaded.selected_index, 0)
        self.assertEqual(len(reloaded.diffs), 2)

    def test_proposal_clear_and_alignment_fallback(self) -> None:
        self.assertIsNone(ti_proposal.load_proposal(self.album))
        self.assertFalse(ti_proposal.clear_proposal(self.album))

        # Broken/duplicate track numbers fall back to sorted path order.
        probes = (
            ik_models.TrackProbe(path="01.mp3", track_number=1),
            ik_models.TrackProbe(path="02.mp3", track_number=1),
        )
        rel = _make_release("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "Discovery", 0.91)
        pairs = ti_proposal.align_tracks(probes, rel)
        assert pairs is not None
        self.assertEqual([p.path for p, _ in pairs], ["01.mp3", "02.mp3"])
        self.assertEqual([t.position for _, t in pairs], [1, 2])

        # Mismatched count returns None and produces empty diffs.
        mismatch = ik_models.IdentifyResult(probes=probes[:1], candidates=(rel,))
        proposal = ti_proposal.build_proposal(self.album, mismatch)
        self.assertEqual(proposal.diffs, ())

        ti_proposal.save_proposal(self.album, proposal)
        self.assertTrue(ti_proposal.clear_proposal(self.album))
        self.assertIsNone(ti_proposal.load_proposal(self.album))
        self.assertFalse(ti_proposal.clear_proposal(self.album))

    def test_proposal_rejects_malformed_json_and_bad_schema(self) -> None:
        prop_dir = ti_proposal.proposal_dir(self.album)
        prop_dir.mkdir(parents=True)
        record = prop_dir / ti_proposal.PROPOSAL_RECORD

        record.write_text("{not-json", encoding="utf-8", newline="\n")
        with self.assertRaises(ConfigError):
            ti_proposal.load_proposal(self.album)

        record.write_text(json.dumps({"schema": 99}), encoding="utf-8", newline="\n")
        with self.assertRaises(ConfigError):
            ti_proposal.load_proposal(self.album)

        record.write_text(json.dumps({"schema": True}), encoding="utf-8", newline="\n")
        with self.assertRaises(ConfigError):
            ti_proposal.load_proposal(self.album)

    def test_proposal_validation_probe_and_symlink_guards(self) -> None:
        from unittest import mock

        # TrackDiff/IdentifyProposal validation error branches.
        with self.assertRaises(ValueError):
            ti_proposal.TrackDiff.from_dict({"path": 123})
        invalid_docs: tuple[dict[str, object], ...] = (
            {"schema": 1, "selected_index": -1},
            {"schema": 1, "auto_pick_mbid": 5},
            {"schema": 1, "degraded_reason": 5},
            {"schema": 1, "candidates": "bad"},
            {"schema": 1, "probes": "bad"},
            {"schema": 1, "diffs": "bad"},
        )
        for doc in invalid_docs:
            with self.subTest(doc=doc), self.assertRaises(ValueError):
                ti_proposal.IdentifyProposal.from_dict(doc)

        # Non-object JSON root and unreadable proposal path.
        prop_dir = ti_proposal.proposal_dir(self.album)
        prop_dir.mkdir(parents=True)
        record = prop_dir / ti_proposal.PROPOSAL_RECORD
        record.write_text("[]", encoding="utf-8", newline="\n")
        with self.assertRaises(ConfigError):
            ti_proposal.load_proposal(self.album)
        record.unlink()
        record.mkdir()
        with self.assertRaises(ConfigError):
            ti_proposal.load_proposal(self.album)

        # Link/junction .proposal directory refused on save and clear.
        def is_prop_link(target: Path) -> bool:
            return Path(target).name == ti_proposal.PROPOSAL_DIR

        with (
            mock.patch.object(
                ti_proposal.ak_run_folders,
                "is_link_or_junction",
                side_effect=is_prop_link,
            ),
            self.assertRaises(ConfigError),
        ):
            ti_proposal.save_proposal(self.album, ti_proposal.IdentifyProposal())
        with (
            mock.patch.object(
                ti_proposal.ak_run_folders,
                "is_link_or_junction",
                side_effect=is_prop_link,
            ),
            self.assertRaises(ConfigError),
        ):
            ti_proposal.clear_proposal(self.album)

        # _frame_text empty and read_current_tag_values on tagless file.
        bare = self.album / "bare.mp3"
        bare.write_bytes(mf.AUDIO_FRAME)
        self.assertEqual(ti_proposal.read_current_tag_values(bare), {})
        from mutagen.id3 import ID3, TIT2

        blank_id3 = ID3()
        blank_id3.add(TIT2(encoding=3, text=[]))
        self.assertEqual(ti_proposal._frame_text(blank_id3, "TIT2"), "")
        mf.write_mp3(self.album / "titled.mp3", {"TIT2": "Hello", "TRCK": "1/1"})
        probed = ti_proposal.probe_mp3_album(self.album)
        by_name = {p.path: p for p in probed}
        self.assertEqual(by_name["bare.mp3"].title, "")
        self.assertEqual(by_name["titled.mp3"].title, "Hello")
        # allowed_paths excludes ignored/linked entries without opening them.
        ignored = self.album / "linked.mp3"
        ignored.write_bytes(mf.AUDIO_FRAME)
        with mock.patch.object(
            ti_proposal.ik_probe,
            "_probe_audio_file",
            wraps=ti_proposal.ik_probe._probe_audio_file,
        ) as spy:
            filtered = ti_proposal.probe_mp3_album(
                self.album, allowed_paths=frozenset({"titled.mp3"})
            )
        self.assertEqual([p.path for p in filtered], ["titled.mp3"])
        self.assertEqual([c.args[1] for c in spy.call_args_list], ["titled.mp3"])
        # Already-populated probe passes through untouched.
        ready = ik_models.TrackProbe(path="ready.mp3", title="Ready", track_number=1)
        with mock.patch.object(
            ti_proposal.ik_probe, "_probe_audio_file", return_value=ready
        ):
            self.assertEqual(
                ti_proposal.probe_mp3_album(
                    self.album, allowed_paths=frozenset({"ready.mp3"})
                ),
                [ready],
            )
