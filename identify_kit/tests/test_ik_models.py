"""JSON round-trip and validation tests for `ik_models`."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

_KIT_ROOT = Path(__file__).resolve().parents[1]
sys.path += [] if str(_KIT_ROOT) in sys.path else [str(_KIT_ROOT)]

import identify_kit  # noqa: E402 - import follows sys.path bootstrap

ik_models = identify_kit.ik_models

_MBID_1 = "11111111-1111-1111-1111-111111111111"
_MBID_2 = "22222222-2222-2222-2222-222222222222"
_MBID_3 = "33333333-3333-3333-3333-333333333333"
_MBID_4 = "44444444-4444-4444-4444-444444444444"
_REC_1 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


class ModelsRoundTripTest(unittest.TestCase):
    """JSON round-trip and validation tests for `ik_models`."""

    def test_identify_result_round_trips(self) -> None:
        probe = ik_models.TrackProbe(
            path="01.mp3",
            duration_seconds=180.5,
            artist="Artist",
            album="Album",
            title="Track",
            track_number=1,
            disc_number=1,
            mb_album_id=_MBID_1,
            mb_recording_id=_REC_1,
        )
        track = ik_models.ReleaseTrack(
            position=1,
            disc_number=1,
            title="Track",
            artist="Artist",
            duration_seconds=180.0,
            recording_id=_REC_1,
            track_id=_MBID_2,
            artist_id=_MBID_3,
            artist_sort="Artist, The",
        )
        cand = ik_models.ReleaseCandidate(
            mbid=_MBID_1,
            title="Album",
            artist="Artist",
            date="2022",
            country="US",
            media_format="CD",
            status="Official",
            track_count=1,
            disc_count=1,
            tracks=(track,),
            score=0.95,
            reasons=("exact track count",),
            release_group_id=_MBID_4,
            artist_id=_MBID_3,
            album_artist_id=_MBID_3,
            album_artist_sort="Artist, The",
            genre="rock",
            is_compilation=False,
        )
        result = ik_models.IdentifyResult(
            probes=(probe,),
            candidates=(cand,),
            auto_pick=cand,
            degraded_reason=None,
        )
        encoded = json.loads(json.dumps(result.to_dict()))
        self.assertEqual(ik_models.IdentifyResult.from_dict(encoded), result)

        no_pick = ik_models.IdentifyResult(
            probes=(ik_models.TrackProbe(path="02.mp3"),),
            candidates=(),
            degraded_reason="fpcalc not installed",
        )
        self.assertEqual(ik_models.IdentifyResult.from_dict(no_pick.to_dict()), no_pick)

    def test_from_dict_rejects_invalid_types(self) -> None:
        bad_probes: tuple[dict[str, object], ...] = (
            {"path": 1},
            {"path": "a.mp3", "artist": 2},
            {"path": "a.mp3", "duration_seconds": True},
            {"path": "a.mp3", "duration_seconds": float("nan")},
            {"path": "a.mp3", "duration_seconds": float("inf")},
            {"path": "a.mp3", "duration_seconds": float("-inf")},
            {"path": "a.mp3", "track_number": True},
        )
        for bad in bad_probes:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ik_models.TrackProbe.from_dict(bad)

        with self.assertRaises(ValueError):
            ik_models.ReleaseTrack.from_dict(
                {"position": True, "disc_number": 1, "title": "T", "artist": "A"}
            )

        bad_cands: tuple[dict[str, object], ...] = (
            {"mbid": "m", "title": "t", "artist": "a", "tracks": "bad"},
            {"mbid": "m", "title": "t", "artist": "a", "disc_count": True},
            {"mbid": "m", "title": "t", "artist": "a", "score": True},
            {"mbid": "m", "title": "t", "artist": "a", "score": float("nan")},
            {"mbid": "m", "title": "t", "artist": "a", "score": float("inf")},
            {"mbid": "m", "title": "t", "artist": "a", "score": float("-inf")},
            {"mbid": "m", "title": "t", "artist": "a", "reasons": [1]},
            {"mbid": "m", "title": "t", "artist": "a", "is_compilation": "yes"},
        )
        for bad in bad_cands:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ik_models.ReleaseCandidate.from_dict(bad)

        bad_results: tuple[dict[str, object], ...] = (
            {"probes": "bad", "candidates": []},
            {"probes": [], "candidates": "bad"},
            {"probes": [], "candidates": [], "auto_pick": "bad"},
            {"probes": [], "candidates": [], "degraded_reason": 123},
        )
        for bad in bad_results:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ik_models.IdentifyResult.from_dict(bad)

        cfg = ik_models.IdentifyConfig(
            auto_pick_min_score=0.9,
            auto_pick_margin=0.05,
            preferred_countries=("US",),
            preferred_formats=("CD",),
        )
        self.assertEqual(ik_models.IdentifyConfig.from_dict(cfg.to_dict()), cfg)


if __name__ == "__main__":  # pragma: no cover - direct test entry point
    unittest.main()
