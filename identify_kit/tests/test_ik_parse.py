"""Tests for MusicBrainz client requests, retries, and `ik_parse` helpers."""

from __future__ import annotations

import json
import sys
import unittest
import urllib.error
from collections.abc import Mapping
from email.message import Message
from pathlib import Path

_KIT_ROOT = Path(__file__).resolve().parents[1]
sys.path += [] if str(_KIT_ROOT) in sys.path else [str(_KIT_ROOT)]

import identify_kit  # noqa: E402 - import follows sys.path bootstrap

ik_clients = identify_kit.ik_clients
ik_parse = identify_kit.ik_parse

_VALID_UUID = "12345678-1234-5678-9abc-def012345678"
_VALID_UUID_UPPER = "12345678-1234-5678-9ABC-DEF012345678"
_REL_UUID_1 = "11111111-1111-1111-1111-111111111111"
_REL_UUID_2 = "22222222-2222-2222-2222-222222222222"
_ARTIST_UUID = "33333333-3333-3333-3333-333333333333"
_GUEST_UUID = "44444444-4444-4444-4444-444444444444"
_RG_UUID = "55555555-5555-5555-5555-555555555555"
_TRACK_UUID = "66666666-6666-6666-6666-666666666666"
_REC_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
_UA = "identify-kit-test/1.0 (test)"


def _const_fetch(body: bytes) -> ik_clients.FetchFn:
    def _fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
        return body

    return _fetch


class MusicBrainzClientTest(unittest.TestCase):
    """Tests for MusicBrainz search, release parsing, genres, and retries."""

    def test_fetch_release_parses_all_picard_mbids_sort_names_and_top_genre(
        self,
    ) -> None:
        seen_urls: list[str] = []

        def fake_fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            seen_urls.append(url)
            self.assertEqual(headers["User-Agent"], _UA)
            payload = {
                "id": _VALID_UUID_UPPER,
                "title": "Picard Album",
                "date": "2023-01-01",
                "country": "GB",
                "status": "Official",
                "artist-credit": [
                    "skip",
                    {
                        "name": "The Band",
                        "joinphrase": " & ",
                        "artist": {
                            "id": _ARTIST_UUID.upper(),
                            "name": "The Band",
                            "sort-name": "Band, The",
                        },
                    },
                    {"artist": {"name": "Partner"}},
                    {"artist": {}},
                ],
                "release-group": {
                    "id": _RG_UUID.upper(),
                    "secondary-types": ["Compilation"],
                    "genres": [{"name": "pop", "count": 99}],
                },
                "genres": [
                    "skip",
                    {"name": "shoegaze", "count": 3},
                    {"name": "dream pop", "count": 7},
                    {"name": "ambient", "count": 7},
                    {"name": "", "count": 50},
                    {"name": "ignored-bool", "count": True},
                ],
                "media": [
                    "skip",
                    {
                        "position": 1,
                        "format": "CD",
                        "track-count": 2,
                        "tracks": [
                            "skip",
                            {
                                "id": _TRACK_UUID.upper(),
                                "position": 1,
                                "title": "Opening",
                                "length": 180000,
                                "recording": {
                                    "id": _REC_UUID.upper(),
                                    "length": 180000,
                                },
                            },
                            {
                                "id": "bad",
                                "title": "Guest Cut",
                                "length": 0,
                                "artist-credit": [
                                    {
                                        "name": "Guest",
                                        "artist": {
                                            "id": _GUEST_UUID.upper(),
                                            "name": "Guest",
                                            "sort-name": "Guest, A",
                                        },
                                    }
                                ],
                                "recording": {"id": "", "length": 90000},
                            },
                        ],
                    },
                ],
            }
            return json.dumps(payload).encode("utf-8")

        cand = ik_clients.fetch_musicbrainz_release(
            _VALID_UUID, user_agent=_UA, fetch_fn=fake_fetch, sleep_fn=lambda _: None
        )
        self.assertIn(
            "inc=recordings+artist-credits+media+release-groups+genres", seen_urls[0]
        )
        self.assertEqual(cand.mbid, _VALID_UUID)
        self.assertEqual(cand.release_group_id, _RG_UUID)
        self.assertEqual(cand.artist_id, _ARTIST_UUID)
        self.assertEqual(cand.album_artist_id, _ARTIST_UUID)
        self.assertEqual(cand.album_artist_sort, "Band, The")
        self.assertEqual(cand.artist, "The Band & Partner")
        self.assertEqual(cand.genre, "ambient")
        self.assertTrue(cand.is_compilation)
        self.assertEqual(cand.tracks[0].track_id, _TRACK_UUID)
        self.assertEqual(cand.tracks[0].recording_id, _REC_UUID)
        self.assertEqual(cand.tracks[0].artist_id, _ARTIST_UUID)
        self.assertEqual(cand.tracks[0].artist_sort, "Band, The")
        self.assertEqual(cand.tracks[0].position, 1)
        self.assertEqual(cand.tracks[1].artist_id, _GUEST_UUID)
        self.assertEqual(cand.tracks[1].artist_sort, "Guest, A")
        self.assertEqual(cand.tracks[1].duration_seconds, 90.0)
        self.assertEqual(cand.tracks[1].position, 2)

    def test_detects_various_artists_compilation_and_rg_genre_fallback(self) -> None:
        payload = {
            "id": _VALID_UUID,
            "title": "VA Mix",
            "artist-credit": [
                {
                    "name": "Various Artists",
                    "artist": {
                        "id": ik_parse.VARIOUS_ARTISTS_MBID,
                        "name": "Various Artists",
                        "sort-name": "Various Artists",
                    },
                }
            ],
            "release-group": {
                "id": _RG_UUID,
                "secondary-types": "not-a-list",
                "genres": [{"name": "Indie Rock", "count": 5}],
            },
            "genres": [],
            "media": [{"position": 1, "format": "CD", "tracks": "bad"}],
        }
        cand = ik_clients.fetch_musicbrainz_release(
            _VALID_UUID,
            user_agent=_UA,
            fetch_fn=_const_fetch(json.dumps(payload).encode("utf-8")),
            sleep_fn=lambda _: None,
        )
        self.assertTrue(cand.is_compilation)
        self.assertEqual(cand.genre, "Indie Rock")
        self.assertEqual(cand.tracks, ())

    def test_search_returns_deduped_mbids_and_handles_empty(self) -> None:
        self.assertEqual(
            ik_clients.search_musicbrainz_releases(
                "", "", 0, user_agent=_UA, fetch_fn=_const_fetch(b"{}")
            ),
            [],
        )
        payload = json.dumps(
            {
                "releases": [
                    {"id": _REL_UUID_1.upper()},
                    {"id": _REL_UUID_1},
                    {"id": _REL_UUID_2},
                    {"id": "bad"},
                    {"id": 123},
                    "skip",
                ]
            }
        ).encode("utf-8")
        ids = ik_clients.search_musicbrainz_releases(
            "Artist!",
            "Album: One",
            10,
            user_agent=_UA,
            fetch_fn=_const_fetch(payload),
            sleep_fn=lambda _: None,
        )
        self.assertEqual(ids, [_REL_UUID_1, _REL_UUID_2])
        self.assertEqual(
            ik_clients.search_musicbrainz_releases(
                "A",
                "",
                0,
                user_agent=_UA,
                fetch_fn=_const_fetch(b'{"releases": "bad"}'),
                sleep_fn=lambda _: None,
            ),
            [],
        )

    def test_retries_429_503_and_fails_on_404_and_bad_json(self) -> None:
        minimal = json.dumps({"id": _VALID_UUID, "title": "Recovered"}).encode("utf-8")
        sleeps: list[float] = []
        calls = 0

        def flaky(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            nonlocal calls
            calls += 1
            if calls == 1:
                hdrs = Message()
                hdrs["Retry-After"] = "bad"
                raise urllib.error.HTTPError(url, 503, "Busy", hdrs, None)
            if calls == 2:
                hdrs = Message()
                hdrs["Retry-After"] = "2.5"
                raise urllib.error.HTTPError(url, 429, "Rate", hdrs, None)
            return minimal

        cand = ik_clients.fetch_musicbrainz_release(
            _VALID_UUID, user_agent=_UA, fetch_fn=flaky, sleep_fn=sleeps.append
        )
        self.assertEqual(cand.title, "Recovered")
        self.assertEqual(sleeps, [1.5, 2.5])

        def always_503(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            hdrs = Message()
            hdrs["Retry-After"] = "0"
            raise urllib.error.HTTPError(url, 503, "Busy", hdrs, None)

        with self.assertRaises(ik_clients.IdentifyClientError):
            ik_clients.fetch_musicbrainz_release(
                _VALID_UUID,
                user_agent=_UA,
                fetch_fn=always_503,
                sleep_fn=lambda _: None,
            )

        attempts = 0

        def not_found(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            nonlocal attempts
            attempts += 1
            raise urllib.error.HTTPError(url, 404, "Missing", Message(), None)

        with self.assertRaises(ik_clients.IdentifyClientError):
            ik_clients.fetch_musicbrainz_release(
                _VALID_UUID, user_agent=_UA, fetch_fn=not_found, sleep_fn=lambda _: None
            )
        self.assertEqual(attempts, 1)

        def offline(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            raise urllib.error.URLError("offline")

        with self.assertRaises(ik_clients.IdentifyClientError):
            ik_clients.fetch_musicbrainz_release(
                _VALID_UUID, user_agent=_UA, fetch_fn=offline, sleep_fn=lambda _: None
            )

        for body in (b"not-json", b"[]", b"{}"):
            with (
                self.subTest(body=body),
                self.assertRaises(ik_clients.IdentifyClientError),
            ):
                ik_clients.fetch_musicbrainz_release(
                    _VALID_UUID,
                    user_agent=_UA,
                    fetch_fn=_const_fetch(body),
                    sleep_fn=lambda _: None,
                )


class ParseHelpersBranchTest(unittest.TestCase):
    """Edge-case coverage for `ik_parse` helpers."""

    def test_retry_uses_pacer_sleep_and_respects_custom_min_interval(self) -> None:
        minimal = json.dumps({"id": _VALID_UUID, "title": "Paced"}).encode("utf-8")
        pacer_sleeps: list[float] = []
        times = iter([5.0, 5.0, 8.0])
        pacer = ik_clients.MusicBrainzPacer(
            min_interval=3.0,
            clock_fn=lambda: next(times),
            sleep_fn=pacer_sleeps.append,
        )
        attempts = 0

        def flaky(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise urllib.error.HTTPError(url, 503, "Busy", Message(), None)
            return minimal

        cand = ik_clients.fetch_musicbrainz_release(
            _VALID_UUID, user_agent=_UA, pacer=pacer, fetch_fn=flaky
        )
        self.assertEqual(cand.title, "Paced")
        self.assertEqual(pacer_sleeps, [3.0])

    def test_parse_helpers_handle_non_standard_inputs(self) -> None:
        self.assertEqual(ik_parse.format_artist_credit("bad"), "")
        self.assertEqual(ik_parse.extract_primary_artist("bad"), ("", ""))
        self.assertEqual(
            ik_parse.extract_primary_artist(["skip", {"name": "no-artist-dict"}]),
            ("", ""),
        )
        self.assertEqual(ik_parse.extract_top_genre("bad"), "")
        self.assertEqual(ik_parse.extract_release_group("bad"), ("", False, ""))
        self.assertIsNone(ik_parse.ms_to_seconds(True))
        self.assertIsNone(ik_parse.ms_to_seconds(0))
        self.assertEqual(ik_parse.parse_release_tracks("bad", "A"), ((), "", 1, 0))
        self.assertIsNone(
            ik_parse.parse_release_object(
                {"id": 123}, parse_mbid_fn=ik_clients.parse_mbid
            )
        )
        self.assertIsNone(
            ik_parse.parse_release_object(
                {"id": "bad"}, parse_mbid_fn=ik_clients.parse_mbid
            )
        )
        # Missing media track-count falls back to len(tracks).
        cand = ik_parse.parse_release_object(
            {
                "id": _VALID_UUID,
                "title": "T",
                "media": [
                    "skip",
                    {
                        "tracks": [
                            {"title": "One", "recording": "bad", "length": None},
                        ]
                    },
                ],
            },
            parse_mbid_fn=ik_clients.parse_mbid,
        )
        self.assertIsNotNone(cand)
        assert cand is not None
        self.assertEqual(cand.track_count, 1)
        self.assertEqual(cand.tracks[0].disc_number, 1)
        self.assertIsNone(cand.tracks[0].duration_seconds)
        self.assertIsNone(ik_parse.ms_to_seconds(10**400))
        self.assertIsNone(ik_parse.ms_to_seconds(float("inf")))
        self.assertIsNone(ik_parse.ms_to_seconds(float("nan")))


if __name__ == "__main__":  # pragma: no cover - direct test entry point
    unittest.main()
