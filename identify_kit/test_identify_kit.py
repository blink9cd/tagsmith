"""Public facade tests, end-to-end discovery tests, and grouped suite loader."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Mapping, Sequence
from pathlib import Path
from unittest import mock

_KIT_ROOT = Path(__file__).resolve().parent
sys.path += [] if str(_KIT_ROOT) in sys.path else [str(_KIT_ROOT)]

import identify_kit  # noqa: E402 - import follows sys.path bootstrap

_MBID_1 = "11111111-1111-1111-1111-111111111111"
_MBID_2 = "22222222-2222-2222-2222-222222222222"
_MBID_3 = "33333333-3333-3333-3333-333333333333"
_MBID_4 = "44444444-4444-4444-4444-444444444444"
_MBID_5 = "55555555-5555-5555-5555-555555555555"
_MBID_6 = "66666666-6666-6666-6666-666666666666"
_REC_1 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
_DEMO_KEY = "demo-acoustid-key"
_UA = "identify-kit-test/1.0 (test)"


def _release_payload(mbid: str, title: str = "Discovered Album") -> bytes:
    return json.dumps(
        {
            "id": mbid,
            "title": title,
            "date": "2022",
            "country": "US",
            "status": "Official",
            "artist-credit": [
                {
                    "name": "Test Artist",
                    "artist": {
                        "id": "99999999-9999-9999-9999-999999999999",
                        "name": "Test Artist",
                        "sort-name": "Artist, Test",
                    },
                }
            ],
            "release-group": {
                "id": "88888888-8888-8888-8888-888888888888",
                "secondary-types": [],
            },
            "genres": [{"name": "electronic", "count": 4}],
            "media": [
                {
                    "position": 1,
                    "format": "CD",
                    "track-count": 1,
                    "tracks": [
                        {
                            "id": "77777777-7777-7777-7777-777777777777",
                            "position": 1,
                            "title": "Track One",
                            "length": 180000,
                            "recording": {"id": _REC_1, "length": 180000},
                        }
                    ],
                }
            ],
        }
    ).encode("utf-8")


def _fake_fpcalc(
    argv: Sequence[str], timeout: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        list(argv),
        0,
        json.dumps({"duration": 180.0, "fingerprint": "FP_DATA"}),
        "",
    )


class FacadeAndDiscoveryTest(unittest.TestCase):
    """End-to-end tests for `identify_kit.identify_album` and facade exports."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)

    def test_acoustid_discovery_when_tags_missing(self) -> None:
        album = self.root / "untagged"
        album.mkdir()
        (album / "01.mp3").write_bytes(b"")
        untagged_probe = [
            identify_kit.ik_models.TrackProbe(
                path="01.mp3", duration_seconds=180.0, artist="", album=""
            )
        ]
        seen_urls: list[str] = []

        def fake_fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            seen_urls.append(url)
            if "api.acoustid.org" in url:
                return json.dumps(
                    {
                        "status": "ok",
                        "results": [
                            {
                                "recordings": [
                                    {
                                        "id": _REC_1,
                                        "releases": [{"id": _MBID_1}],
                                    }
                                ]
                            }
                        ],
                    }
                ).encode("utf-8")
            if f"/release/{_MBID_1}" in url:
                return _release_payload(_MBID_1)
            return b'{"releases": []}'

        with mock.patch.object(
            identify_kit.ik_probe, "probe_album", return_value=untagged_probe
        ):
            result = identify_kit.identify_album(
                album,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                api_key=_DEMO_KEY,
                run_fn=_fake_fpcalc,
                fetch_fn=fake_fetch,
                sleep_fn=lambda _: None,
                which_fn=lambda _: "/usr/bin/fpcalc",
            )

        self.assertIsNone(result.degraded_reason)
        self.assertEqual(len(result.candidates), 1)
        self.assertEqual(result.candidates[0].mbid, _MBID_1)
        self.assertEqual(result.candidates[0].title, "Discovered Album")
        self.assertTrue(any("meta=recordings+releaseids" in u for u in seen_urls))
        self.assertFalse(any("/release?" in u for u in seen_urls))

    def test_folder_name_fallback_dash_and_parent_child(self) -> None:
        dash_album = self.root / "Dash Artist - Dash Album"
        dash_album.mkdir()
        (dash_album / "01.mp3").write_bytes(b"")

        nested_album = self.root / "Parent Artist" / "Child Album"
        nested_album.mkdir(parents=True)
        (nested_album / "01.mp3").write_bytes(b"")

        untagged_probe = [
            identify_kit.ik_models.TrackProbe(
                path="01.mp3", duration_seconds=180.0, artist="", album=""
            )
        ]
        search_queries: list[str] = []

        def fake_fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            if "/release?" in url:
                search_queries.append(url)
                return json.dumps({"releases": [{"id": _MBID_1}]}).encode("utf-8")
            return _release_payload(_MBID_1)

        with mock.patch.object(
            identify_kit.ik_probe, "probe_album", return_value=untagged_probe
        ):
            res_dash = identify_kit.identify_album(
                dash_album,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                api_key=None,
                fetch_fn=fake_fetch,
                sleep_fn=lambda _: None,
            )
            res_nested = identify_kit.identify_album(
                nested_album,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                api_key=None,
                fetch_fn=fake_fetch,
                sleep_fn=lambda _: None,
            )

        self.assertEqual(res_dash.degraded_reason, identify_kit.REASON_NO_API_KEY)
        self.assertEqual(res_dash.candidates[0].mbid, _MBID_1)
        self.assertEqual(res_nested.candidates[0].mbid, _MBID_1)
        self.assertEqual(len(search_queries), 2)
        self.assertIn("Dash+Artist", search_queries[0])
        self.assertIn("Dash+Album", search_queries[0])
        self.assertIn("Parent+Artist", search_queries[1])
        self.assertIn("Child+Album", search_queries[1])

    def test_merges_dedups_and_caps_candidates_at_five(self) -> None:
        album = self.root / "album"
        album.mkdir()
        (album / "01.mp3").write_bytes(b"")
        (album / "02.mp3").write_bytes(b"")
        probes = [
            identify_kit.ik_models.TrackProbe(
                path="01.mp3", duration_seconds=180.0, artist="A", album="B"
            ),
            identify_kit.ik_models.TrackProbe(
                path="02.mp3", duration_seconds=180.0, artist="A", album="B"
            ),
        ]
        hydrated_ids: list[str] = []

        def fake_fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            if "api.acoustid.org" in url:
                rels = (
                    [_MBID_2, _MBID_3, _MBID_1] if "FP1" in url else [_MBID_1, _MBID_4]
                )
                return json.dumps(
                    {
                        "status": "ok",
                        "results": [
                            {
                                "recordings": [
                                    {
                                        "id": _REC_1,
                                        "releases": [{"id": rid} for rid in rels],
                                    }
                                ]
                            }
                        ],
                    }
                ).encode("utf-8")
            if "/release?" in url:
                return json.dumps(
                    {"releases": [{"id": _MBID_1}, {"id": _MBID_5}, {"id": _MBID_6}]}
                ).encode("utf-8")
            for mid in (_MBID_1, _MBID_2, _MBID_3, _MBID_4, _MBID_5, _MBID_6):
                if f"/release/{mid}" in url:
                    hydrated_ids.append(mid)
                    if mid == _MBID_4:
                        raise identify_kit.ik_clients.IdentifyClientError("skip")
                    return _release_payload(mid)
            return b"{}"

        fp_iter = iter(["FP1", "FP2"])

        def fake_run(
            argv: Sequence[str], timeout: float
        ) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                list(argv),
                0,
                json.dumps({"duration": 180.0, "fingerprint": next(fp_iter)}),
                "",
            )

        with mock.patch.object(
            identify_kit.ik_probe, "probe_album", return_value=probes
        ):
            result = identify_kit.identify_album(
                album,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                api_key=_DEMO_KEY,
                run_fn=fake_run,
                fetch_fn=fake_fetch,
                sleep_fn=lambda _: None,
                which_fn=lambda _: "/usr/bin/fpcalc",
            )

        self.assertEqual(len(hydrated_ids), identify_kit.MAX_HYDRATE_CANDIDATES)
        self.assertEqual(hydrated_ids[0], _MBID_1)
        self.assertEqual(len(result.candidates), 4)

    def test_degrades_when_fpcalc_missing_or_run_raises_fnf(self) -> None:
        album = self.root / "Artist - Album"
        album.mkdir()
        (album / "01.mp3").write_bytes(b"")
        probes = [
            identify_kit.ik_models.TrackProbe(
                path="01.mp3", duration_seconds=180.0, artist="A", album="B"
            )
        ]

        def fake_fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            if "/release?" in url:
                return json.dumps({"releases": [{"id": _MBID_1}]}).encode("utf-8")
            return _release_payload(_MBID_1)

        def missing_run(
            argv: Sequence[str], timeout: float
        ) -> subprocess.CompletedProcess[str]:
            raise FileNotFoundError("fpcalc")

        with mock.patch.object(
            identify_kit.ik_probe, "probe_album", return_value=probes
        ):
            res_which = identify_kit.identify_album(
                album,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                api_key=_DEMO_KEY,
                fetch_fn=fake_fetch,
                sleep_fn=lambda _: None,
                which_fn=lambda _: None,
            )
            res_fnf = identify_kit.identify_album(
                album,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                api_key=_DEMO_KEY,
                run_fn=missing_run,
                fetch_fn=fake_fetch,
                sleep_fn=lambda _: None,
                which_fn=lambda _: "/usr/bin/fpcalc",
            )

        self.assertEqual(res_which.degraded_reason, identify_kit.REASON_NO_FPCALC)
        self.assertEqual(res_fnf.degraded_reason, identify_kit.REASON_NO_FPCALC)

    def test_explicit_mbid_and_empty_folder_and_run_error(self) -> None:
        album = self.root / "plain"
        album.mkdir()
        (album / "01.mp3").write_bytes(b"")
        probes = [identify_kit.ik_models.TrackProbe(path="01.mp3")]

        with mock.patch.object(
            identify_kit.ik_probe, "probe_album", return_value=probes
        ):
            explicit = identify_kit.identify_album(
                album,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                mbid=_MBID_1,
                fetch_fn=lambda u, t, h: _release_payload(_MBID_1),
                sleep_fn=lambda _: None,
            )
            self.assertEqual(explicit.candidates[0].mbid, _MBID_1)
            self.assertIsNone(explicit.degraded_reason)

            def bad_run(
                argv: Sequence[str], timeout: float
            ) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(list(argv), 2, "", "boom")

            with self.assertRaises(identify_kit.ik_clients.IdentifyClientError):
                identify_kit.identify_album(
                    album,
                    identify_kit.ik_models.IdentifyConfig(),
                    user_agent=_UA,
                    api_key=_DEMO_KEY,
                    run_fn=bad_run,
                    fetch_fn=lambda u, t, h: b"{}",
                    sleep_fn=lambda _: None,
                    which_fn=lambda _: "/usr/bin/fpcalc",
                )

    def test_empty_tag_and_no_folder_name_skips_search(self) -> None:
        # Simulate an album path whose folder name and parent name are blank.
        fake_dir = mock.MagicMock(spec=Path)
        fake_dir.name = ""
        fake_dir.parent = fake_dir
        fake_dir.__truediv__.return_value = Path("01.mp3")
        called = False

        def track_fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            nonlocal called
            called = True
            return b"{}"

        with mock.patch.object(identify_kit.ik_probe, "probe_album", return_value=[]):
            res = identify_kit.identify_album(
                fake_dir,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                api_key=None,
                fetch_fn=track_fetch,
                sleep_fn=lambda _: None,
            )
        self.assertFalse(called)
        self.assertEqual(res.candidates, ())
        self.assertIsNone(res.auto_pick)

    def test_skips_mb_search_when_acoustid_fills_cap(self) -> None:
        album = self.root / "tagged"
        album.mkdir()
        (album / "01.mp3").write_bytes(b"")
        probes = [
            identify_kit.ik_models.TrackProbe(
                path="01.mp3", duration_seconds=180.0, artist="Artist", album="Album"
            )
        ]
        seen_urls: list[str] = []
        five = [_MBID_1, _MBID_2, _MBID_3, _MBID_4, _MBID_5]

        def fake_fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            seen_urls.append(url)
            if "api.acoustid.org" in url:
                return json.dumps(
                    {
                        "status": "ok",
                        "results": [
                            {
                                "recordings": [
                                    {
                                        "id": _REC_1,
                                        "releases": [{"id": mid} for mid in five],
                                    }
                                ]
                            }
                        ],
                    }
                ).encode("utf-8")
            for mid in five:
                if f"/release/{mid}" in url:
                    return _release_payload(mid)
            return b"{}"

        with mock.patch.object(
            identify_kit.ik_probe, "probe_album", return_value=probes
        ):
            result = identify_kit.identify_album(
                album,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                api_key=_DEMO_KEY,
                run_fn=_fake_fpcalc,
                fetch_fn=fake_fetch,
                sleep_fn=lambda _: None,
                which_fn=lambda _: "/usr/bin/fpcalc",
            )
        self.assertEqual(len(result.candidates), 5)
        self.assertFalse(any("/release?" in u for u in seen_urls))

    def test_shared_pacer_enforces_spacing_across_albums(self) -> None:
        album_a = self.root / "a"
        album_b = self.root / "b"
        album_a.mkdir()
        album_b.mkdir()
        (album_a / "01.mp3").write_bytes(b"")
        (album_b / "01.mp3").write_bytes(b"")
        sleeps: list[float] = []
        times = iter([10.0, 10.0, 10.4, 11.0])
        pacer = identify_kit.ik_clients.MusicBrainzPacer(
            min_interval=1.0,
            clock_fn=lambda: next(times),
            sleep_fn=sleeps.append,
        )
        probes = [identify_kit.ik_models.TrackProbe(path="01.mp3")]
        with mock.patch.object(
            identify_kit.ik_probe, "probe_album", return_value=probes
        ):
            identify_kit.identify_album(
                album_a,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                mbid=_MBID_1,
                pacer=pacer,
                fetch_fn=lambda u, t, h: _release_payload(_MBID_1),
            )
            identify_kit.identify_album(
                album_b,
                identify_kit.ik_models.IdentifyConfig(),
                user_agent=_UA,
                mbid=_MBID_2,
                pacer=pacer,
                fetch_fn=lambda u, t, h: _release_payload(_MBID_2),
            )
        self.assertEqual(len(sleeps), 1)
        self.assertAlmostEqual(sleeps[0], 0.6)

    def test_exports_all_expected_names(self) -> None:
        for name in (
            "ik_models",
            "ik_parse",
            "ik_clients",
            "ik_ranker",
            "ik_probe",
            "identify_album",
            "MAX_HYDRATE_CANDIDATES",
            "REASON_NO_API_KEY",
            "REASON_NO_FPCALC",
        ):
            self.assertIn(name, identify_kit.__all__)
            self.assertTrue(hasattr(identify_kit, name))


def load_tests(
    _loader: unittest.TestLoader, tests: unittest.TestSuite, _pattern: str | None
) -> unittest.TestSuite:
    """Fold every suite under ``tests/`` beside this file's own tests."""
    suite_dir = _KIT_ROOT / "tests"
    grouped = unittest.TestLoader().discover(
        str(suite_dir), pattern="test_*.py", top_level_dir=str(suite_dir)
    )
    return unittest.TestSuite([tests, grouped])


if __name__ == "__main__":  # pragma: no cover - direct test entry point
    unittest.main()
