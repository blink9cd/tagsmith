"""Tests for the Apple and Cover Art Archive sources, at the fake fetch seam."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

settings.register_profile("tagsmith_ta_sources_a", derandomize=True, deadline=None)
settings.load_profile("tagsmith_ta_sources_a")

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_source_apple  # noqa: E402 - import follows the src sys.path bootstrap
import ta_source_caa as caa  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import Query, SourceName, SourceUnavailableError  # noqa: E402

_QUERY = Query(artist="Example Band", album="First Record", year=2001, track_count=10)
_ITUNES = "https://itunes.apple.com/"
_MBID = "0f0e0d0c-0b0a-4908-8706-050403020100"


def _itunes_reply(album: str) -> bytes:
    """An iTunes Search reply holding one album by the query's artist."""
    row = {
        "wrapperType": "collection",
        "artistName": "Example Band",
        "collectionName": album,
        "artistId": 1,
        "releaseDate": "2001-05-01T07:00:00Z",
        "trackCount": 10,
        "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/x/y.jpg/100x100bb.jpg",
    }
    return json.dumps({"resultCount": 1, "results": [row]}).encode()


class AppleTest(unittest.TestCase):
    def test_found_cover_is_asked_at_max_px_as_jpeg(self) -> None:
        fetch = af.FakeFetch({_ITUNES: _itunes_reply("First Record")})
        found = ta_source_apple.search_apple(
            _QUERY, fetch, headers={"User-Agent": "t"}, max_px=3000
        )
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].source, SourceName.APPLE)
        self.assertTrue(found[0].image_url.endswith("/3000x3000bb.jpg"))
        self.assertEqual(
            (found[0].artist, found[0].album), ("Example Band", "First Record")
        )
        self.assertTrue(all(call[1] == {"User-Agent": "t"} for call in fetch.calls))

    def test_no_match_is_empty_and_a_failed_lookup_raises(self) -> None:
        none = af.FakeFetch(
            {_ITUNES: json.dumps({"resultCount": 0, "results": []}).encode()}
        )
        self.assertEqual(
            ta_source_apple.search_apple(_QUERY, none, headers={}, max_px=3000), ()
        )
        down = af.FakeFetch({})
        with self.assertRaises(SourceUnavailableError):
            ta_source_apple.search_apple(_QUERY, down, headers={}, max_px=3000)


def _mb_reply(*releases: object) -> bytes:
    """A MusicBrainz release search reply."""
    return json.dumps({"releases": list(releases)}).encode()


_RELEASE = {
    "id": _MBID,
    "title": "First Record",
    "date": "2001-05-01",
    "track-count": 10,
    "artist-credit": [{"name": "Example", "joinphrase": " "}, {"name": "Band"}],
}


class CoverArtArchiveTest(unittest.TestCase):
    def test_lucene_phrase_escapes_every_special_character(self) -> None:
        self.assertEqual(caa.lucene_phrase('AC/DC: "Live"'), '"AC\\/DC\\: \\"Live\\""')

    def test_search_url_sends_only_artist_and_album(self) -> None:
        url = caa.search_url(_QUERY)
        self.assertTrue(url.startswith("https://musicbrainz.org/ws/2/release/?"))
        self.assertIn("First+Record", url)
        self.assertIn("Example+Band", url)
        self.assertNotIn("2001", url)

    def test_releases_become_front_cover_candidates(self) -> None:
        fetch = af.FakeFetch({"https://musicbrainz.org/": _mb_reply(_RELEASE)})
        found = caa.search_caa(_QUERY, fetch, headers={})
        self.assertEqual(
            found[0].image_url, f"https://coverartarchive.org/release/{_MBID}/front"
        )
        self.assertEqual(
            (found[0].artist, found[0].year, found[0].track_count),
            ("Example Band", 2001, 10),
        )

    def test_malformed_releases_are_skipped(self) -> None:
        bad_rows = [
            {"id": "not-an-mbid", "title": "X", "artist-credit": []},
            {"id": _MBID, "title": 3, "artist-credit": []},
            {"id": _MBID, "title": "X", "artist-credit": "Example"},
            {"id": _MBID, "title": "X", "artist-credit": [{"name": 4}]},
            {"id": _MBID, "title": "X", "artist-credit": ["Example"]},
            {"id": 7, "title": "X", "artist-credit": []},
            {"id": _MBID, "title": "X", "artist-credit": []},
            "not a row",
        ]
        doc = json.loads(_mb_reply(*bad_rows))
        self.assertEqual(caa.parse_releases(doc), ())
        self.assertEqual(caa.parse_releases({"releases": "x"}), ())
        self.assertEqual(caa.parse_releases([]), ())

    def test_odd_dates_and_counts_are_dropped_not_fatal(self) -> None:
        row = dict(_RELEASE, date="unknown", **{"track-count": "ten"})
        found = caa.parse_releases({"releases": [row]})
        self.assertEqual((found[0].year, found[0].track_count), (None, None))
        flagged = dict(_RELEASE, date=5, **{"track-count": True})
        found = caa.parse_releases({"releases": [flagged]})
        self.assertEqual((found[0].year, found[0].track_count), (None, None))

    def test_a_non_string_joinphrase_is_ignored(self) -> None:
        row = dict(_RELEASE, **{"artist-credit": [{"name": "Solo", "joinphrase": 3}]})
        self.assertEqual(caa.parse_releases({"releases": [row]})[0].artist, "Solo")

    def test_unreachable_raises(self) -> None:
        with self.assertRaises(SourceUnavailableError):
            caa.search_caa(_QUERY, af.FakeFetch({}), headers={})

    @given(st.text(max_size=64))
    def test_fuzz_lucene_phrase(self, text: str) -> None:
        phrase = caa.lucene_phrase(text)
        self.assertTrue(phrase.startswith('"') and phrase.endswith('"'))
        inner = phrase[1:-1]
        index = 0
        while index < len(inner):
            if inner[index] == "\\":
                index += 2
                continue
            self.assertNotIn(inner[index], caa.LUCENE_SPECIAL)
            index += 1


if __name__ == "__main__":
    unittest.main()
