"""Tests for `ik_ranker`: deterministic scoring and auto-pick selection."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_KIT_ROOT = Path(__file__).resolve().parents[1]
sys.path += [] if str(_KIT_ROOT) in sys.path else [str(_KIT_ROOT)]

import identify_kit  # noqa: E402 - import follows sys.path bootstrap

ik_models = identify_kit.ik_models
ik_ranker = identify_kit.ik_ranker


def _probe(
    name: str,
    duration: float | None = 200.0,
    artist: str = "Test Artist",
    album: str = "Test Album",
) -> ik_models.TrackProbe:
    return ik_models.TrackProbe(
        path=name, duration_seconds=duration, artist=artist, album=album
    )


def _candidate(
    mbid: str,
    *,
    title: str = "Test Album",
    artist: str = "Test Artist",
    country: str = "US",
    status: str = "Official",
    media_format: str = "CD",
    tracks: tuple[ik_models.ReleaseTrack, ...] = (),
    track_count: int | None = None,
) -> ik_models.ReleaseCandidate:
    count = len(tracks) if track_count is None else track_count
    return ik_models.ReleaseCandidate(
        mbid=mbid,
        title=title,
        artist=artist,
        country=country,
        status=status,
        media_format=media_format,
        track_count=count,
        tracks=tracks,
    )


class RankCandidatesTest(unittest.TestCase):
    """Tests for `rank_candidates`."""

    def test_empty_candidates_returns_empty_list(self) -> None:
        self.assertEqual(
            ik_ranker.rank_candidates(
                [_probe("01.mp3")], [], {}, ik_models.IdentifyConfig()
            ),
            [],
        )

    def test_acoustid_agreement_ranks_matching_release_first(self) -> None:
        probes = [_probe("01.mp3", 180.0), _probe("02.mp3", 210.0)]
        matching = _candidate(
            "00000000-0000-0000-0000-000000000001",
            tracks=(
                ik_models.ReleaseTrack(1, 1, "A", "Test Artist", 181.0, "rec-1"),
                ik_models.ReleaseTrack(2, 1, "B", "Test Artist", 209.0, "rec-2"),
            ),
        )
        no_recs = _candidate(
            "00000000-0000-0000-0000-000000000002",
            tracks=(
                ik_models.ReleaseTrack(1, 1, "A", "Test Artist", 180.0, ""),
                ik_models.ReleaseTrack(2, 1, "B", "Test Artist", 210.0, ""),
            ),
        )
        acoustid = {"01.mp3": frozenset({"rec-1"}), "02.mp3": frozenset({"rec-2"})}

        ranked = ik_ranker.rank_candidates(
            probes, [no_recs, matching], acoustid, ik_models.IdentifyConfig()
        )
        self.assertEqual(ranked[0].mbid, matching.mbid)
        self.assertGreater(ranked[0].score, ranked[1].score)

    def test_degraded_ranking_tracks_duration_and_tags(self) -> None:
        probes = [_probe("01.mp3", 180.0), _probe("02.mp3", 240.0)]
        good = _candidate(
            "00000000-0000-0000-0000-000000000001",
            tracks=(
                ik_models.ReleaseTrack(1, 1, "T1", "Test Artist", 182.0),
                ik_models.ReleaseTrack(2, 1, "T2", "Test Artist", 238.0),
            ),
        )
        mid = _candidate(
            "00000000-0000-0000-0000-000000000002",
            tracks=(
                ik_models.ReleaseTrack(1, 1, "T1", "Test Artist", 190.0),
                ik_models.ReleaseTrack(2, 1, "T2", "Test Artist", 250.0),
            ),
        )
        bad_dur = _candidate(
            "00000000-0000-0000-0000-000000000003",
            tracks=(
                ik_models.ReleaseTrack(1, 1, "T1", "Test Artist", 300.0),
                ik_models.ReleaseTrack(2, 1, "T2", "Test Artist", 400.0),
            ),
        )
        off_one = _candidate("00000000-0000-0000-0000-000000000004", track_count=3)
        off_two = _candidate("00000000-0000-0000-0000-000000000005", track_count=4)
        bad_count = _candidate(
            "00000000-0000-0000-0000-000000000006",
            title="Different",
            artist="Other",
            status="Bootleg",
            track_count=12,
        )

        ranked = ik_ranker.rank_candidates(
            probes,
            [bad_count, off_two, off_one, bad_dur, mid, good],
            {},
            ik_models.IdentifyConfig(),
        )
        self.assertEqual(ranked[0].mbid, good.mbid)
        self.assertGreaterEqual(ranked[0].score, 0.85)
        self.assertGreater(ranked[0].score, ranked[-1].score)

    def test_missing_durations_tags_and_track_counts(self) -> None:
        probes = [_probe("01.mp3", None, artist="", album="")]
        cand = _candidate(
            "00000000-0000-0000-0000-000000000001",
            artist="",
            title="",
            track_count=0,
            tracks=(ik_models.ReleaseTrack(1, 1, "T1", "", None),),
        )
        ranked = ik_ranker.rank_candidates(
            probes, [cand], {}, ik_models.IdentifyConfig()
        )
        self.assertIn("no local artist/album tags", ranked[0].reasons)
        self.assertIn("no comparable track durations", ranked[0].reasons)

        empty_ranked = ik_ranker.rank_candidates(
            [], [cand], {}, ik_models.IdentifyConfig()
        )
        self.assertIn("track count unknown (0 vs 1)", empty_ranked[0].reasons)
        self.assertEqual(ik_ranker._text_similarity("Artist", ""), 0.0)

    def test_preferred_countries_and_formats_break_ties(self) -> None:
        probes = [_probe("01.mp3", 200.0)]
        tracks = (ik_models.ReleaseTrack(1, 1, "T1", "Test Artist", 200.0),)
        jp_vinyl = _candidate(
            "00000000-0000-0000-0000-000000000001",
            country="JP",
            media_format='12" Vinyl',
            tracks=tracks,
        )
        us_cd = _candidate(
            "00000000-0000-0000-0000-000000000002",
            country="US",
            media_format="CD",
            tracks=tracks,
        )
        cfg = ik_models.IdentifyConfig(
            preferred_countries=("US", "GB"),
            preferred_formats=("CD", "Digital Media"),
        )
        ranked = ik_ranker.rank_candidates(probes, [jp_vinyl, us_cd], {}, cfg)
        self.assertEqual(ranked[0].mbid, us_cd.mbid)
        self.assertGreater(ranked[0].score, ranked[1].score)


class ChooseAutoPickTest(unittest.TestCase):
    """Tests for `choose_auto_pick`."""

    def test_empty_single_and_multiple_margin_rules(self) -> None:
        cfg = ik_models.IdentifyConfig(auto_pick_min_score=0.85, auto_pick_margin=0.10)
        self.assertIsNone(ik_ranker.choose_auto_pick([], cfg))

        high = _candidate("00000000-0000-0000-0000-000000000001")
        high = ik_models.ReleaseCandidate(
            mbid=high.mbid, title="A", artist="B", score=0.92
        )
        low = ik_models.ReleaseCandidate(
            mbid="00000000-0000-0000-0000-000000000002",
            title="A",
            artist="B",
            score=0.84,
        )
        close = ik_models.ReleaseCandidate(
            mbid="00000000-0000-0000-0000-000000000003",
            title="A",
            artist="B",
            score=0.85,
        )
        far = ik_models.ReleaseCandidate(
            mbid="00000000-0000-0000-0000-000000000004",
            title="A",
            artist="B",
            score=0.80,
        )
        self.assertEqual(ik_ranker.choose_auto_pick([high], cfg), high)
        self.assertIsNone(ik_ranker.choose_auto_pick([low], cfg))
        self.assertIsNone(ik_ranker.choose_auto_pick([high, close], cfg))
        self.assertEqual(ik_ranker.choose_auto_pick([high, far], cfg), high)


if __name__ == "__main__":  # pragma: no cover - direct test entry point
    unittest.main()
