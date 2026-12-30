"""Tests for the Discogs and Deezer sources, at the fake fetch seam."""

from __future__ import annotations

import json
import sys
import unittest
import urllib.error
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_source_deezer as dz  # noqa: E402 - import follows the src sys.path bootstrap
import ta_source_discogs as dg  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import Query, Secret, SourceName, SourceUnavailableError  # noqa: E402

_QUERY = Query(artist="Example Band", album="First Record", year=2001, track_count=10)
_TOKEN = Secret("<discogs-token>")


def _search(*ids: int) -> bytes:
    return json.dumps({"results": [{"id": i, "type": "release"} for i in ids]}).encode()


def _release(release_id: int, *, images: list[dict[str, object]]) -> bytes:
    doc = {
        "id": release_id,
        "title": "First Record",
        "year": 2001,
        "artists": [{"name": "Example Band (2)", "join": ""}],
        "tracklist": [{"type_": "track"}] * 10,
        "images": images,
    }
    return json.dumps(doc).encode()


_PRIMARY = {
    "type": "primary",
    "uri": "https://i.discogs.example/a.jpg",
    "width": 1400,
    "height": 1400,
}


class DiscogsTest(unittest.TestCase):
    def test_primary_image_of_each_release_with_the_token_only_on_discogs(self) -> None:
        fetch = af.FakeFetch(
            {
                "https://api.discogs.com/database/search": _search(7, 8),
                "https://api.discogs.com/releases/7": _release(7, images=[_PRIMARY]),
                "https://api.discogs.com/releases/8": _release(8, images=[]),
            }
        )
        found = dg.search_discogs(
            _QUERY, fetch, headers={"User-Agent": "t"}, token=_TOKEN
        )
        self.assertEqual(
            [c.image_url for c in found], ["https://i.discogs.example/a.jpg"]
        )
        self.assertEqual(found[0].artist, "Example Band")
        self.assertEqual((found[0].year, found[0].track_count), (2001, 10))
        for url, headers, _limit in fetch.calls:
            self.assertTrue(url.startswith("https://api.discogs.com/"))
            self.assertEqual(headers["Authorization"], "Discogs token=<discogs-token>")
            self.assertNotIn("token", url)

    def test_secondary_image_when_no_primary(self) -> None:
        secondary = dict(_PRIMARY, type="secondary")
        fetch = af.FakeFetch(
            {
                "https://api.discogs.com/database/search": _search(7),
                "https://api.discogs.com/releases/7": _release(7, images=[secondary]),
            }
        )
        self.assertEqual(
            len(dg.search_discogs(_QUERY, fetch, headers={}, token=_TOKEN)), 1
        )

    def test_refused_token_is_unavailable_and_never_quoted(self) -> None:
        refused = urllib.error.HTTPError("u", 401, "no", {}, None)  # type: ignore[arg-type]
        fetch = af.FakeFetch({"https://api.discogs.com/": refused})
        with self.assertRaises(SourceUnavailableError) as caught:
            dg.search_discogs(_QUERY, fetch, headers={}, token=_TOKEN)
        self.assertNotIn("discogs-token", str(caught.exception))

    def test_malformed_replies_yield_nothing(self) -> None:
        fetch = af.FakeFetch(
            {
                "https://api.discogs.com/database/search": json.dumps(
                    {"results": [{"id": "x"}, 3]}
                ).encode(),
            }
        )
        self.assertEqual(dg.search_discogs(_QUERY, fetch, headers={}, token=_TOKEN), ())


class DiscogsParserTest(unittest.TestCase):
    """Hostile replies are skipped row by row, never crash, and never quote the token."""

    def _run(self, search: bytes, release: bytes | None = None) -> tuple[object, ...]:
        replies: dict[str, bytes | BaseException] = {
            "https://api.discogs.com/database/search": search
        }
        if release is not None:
            replies["https://api.discogs.com/releases/"] = release
        return dg.search_discogs(
            _QUERY, af.FakeFetch(replies), headers={}, token=_TOKEN
        )

    def test_search_replies_of_the_wrong_shape(self) -> None:
        for body in (b"[]", b'{"results": 5}', b'{"results": [{"id": true}]}'):
            with self.subTest(body=body):
                self.assertEqual(self._run(body), ())

    def _release_doc(self, **change: object) -> bytes:
        doc: dict[str, object] = {
            "title": "T",
            "year": 2001,
            "artists": [{"name": "A"}],
            "tracklist": [],
            "images": [{"uri": "https://i.example/a.jpg"}],
        }
        doc.update(change)
        return json.dumps(doc).encode()

    def test_a_release_missing_a_part_is_skipped(self) -> None:
        bad = (
            b"[]",
            self._release_doc(title=5),
            self._release_doc(artists=[]),
            self._release_doc(artists="x"),
            self._release_doc(artists=[3]),
            self._release_doc(artists=[{"name": 3}]),
            self._release_doc(images="x"),
            self._release_doc(images=[{"uri": ""}, 4]),
        )
        for release in bad:
            with self.subTest(release=release):
                self.assertEqual(self._run(_search(1), release), ())

    def test_optional_fields_and_joined_artists(self) -> None:
        release = self._release_doc(
            year=True,
            tracklist=None,
            artists=[{"name": "A (3)", "join": "&"}, {"name": "B", "join": 4}],
        )
        (found,) = self._run(_search(1), release)
        self.assertEqual(
            (found.artist, found.year, found.track_count, found.image_url),  # type: ignore[attr-defined]
            ("A & B", None, None, "https://i.example/a.jpg"),
        )

    def test_only_a_numeric_disambiguation_suffix_is_stripped(self) -> None:
        release = self._release_doc(artists=[{"name": "X (Live)"}])
        (found,) = self._run(_search(1), release)
        self.assertEqual(found.artist, "X (Live)")  # type: ignore[attr-defined]

    def test_one_failed_release_lookup_keeps_the_others(self) -> None:
        gone = urllib.error.HTTPError("u", 404, "no", {}, None)  # type: ignore[arg-type]
        fetch = af.FakeFetch(
            {
                "https://api.discogs.com/database/search": _search(7, 8),
                "https://api.discogs.com/releases/7": gone,
                "https://api.discogs.com/releases/8": _release(8, images=[_PRIMARY]),
            }
        )
        found = dg.search_discogs(_QUERY, fetch, headers={}, token=_TOKEN)
        self.assertEqual(len(found), 1)

    def test_failures_never_quote_the_token(self) -> None:
        for reply in (
            urllib.error.HTTPError("u", 500, "no", {}, None),  # type: ignore[arg-type]
            OSError(_TOKEN.reveal()),
            b"not json",
        ):
            with (
                self.subTest(reply=reply),
                self.assertRaises(SourceUnavailableError) as caught,
            ):
                dg.search_discogs(
                    _QUERY,
                    af.FakeFetch({"https://api.discogs.com/": reply}),
                    headers={},
                    token=_TOKEN,
                )
            self.assertNotIn("discogs-token", str(caught.exception))
        self.assertNotIn("discogs-token", repr(_TOKEN))


class DeezerParserTest(unittest.TestCase):
    def _run(self, doc: object) -> tuple[object, ...]:
        fetch = af.FakeFetch({"https://api.deezer.com/": json.dumps(doc).encode()})
        return dz.search_deezer(_QUERY, fetch, headers={})

    def test_replies_of_the_wrong_shape(self) -> None:
        docs: tuple[object, ...] = (
            [],
            {"data": 3},
            {"data": [7, {"title": "T", "artist": "x", "cover_xl": "u"}]},
        )
        for doc in docs:
            with self.subTest(doc=doc):
                self.assertEqual(self._run(doc), ())

    def test_a_boolean_track_count_is_ignored(self) -> None:
        row = {
            "title": "T",
            "artist": {"name": "A"},
            "cover_xl": "https://x.example/c.jpg",
            "nb_tracks": True,
        }
        (found,) = self._run({"data": [row]})
        self.assertIsNone(found.track_count)  # type: ignore[attr-defined]


class DeezerTest(unittest.TestCase):
    def test_largest_cover_field(self) -> None:
        reply = {
            "data": [
                {
                    "title": "First Record",
                    "artist": {"name": "Example Band"},
                    "cover_xl": "https://e-cdns.example/1000x1000.jpg",
                    "nb_tracks": 10,
                },
                {"title": "No Cover", "artist": {"name": "Example Band"}},
            ]
        }
        fetch = af.FakeFetch({"https://api.deezer.com/": json.dumps(reply).encode()})
        found = dz.search_deezer(_QUERY, fetch, headers={})
        self.assertEqual([c.source for c in found], [SourceName.DEEZER])
        self.assertEqual(found[0].track_count, 10)
        self.assertIn("album%3A%22First+Record%22", fetch.calls[0][0])

    def test_an_error_body_is_unavailable(self) -> None:
        reply = json.dumps({"error": {"type": "Exception", "code": 4}}).encode()
        with self.assertRaises(SourceUnavailableError):
            dz.search_deezer(
                _QUERY, af.FakeFetch({"https://api.deezer.com/": reply}), headers={}
            )

    def test_quotes_in_names_are_dropped_from_the_query(self) -> None:
        query = Query(artist='The "Band"', album="A", year=None, track_count=1)
        fetch = af.FakeFetch({"https://api.deezer.com/": b'{"data": []}'})
        self.assertEqual(dz.search_deezer(query, fetch, headers={}), ())
        self.assertIn("artist%3A%22The+Band%22", fetch.calls[0][0])
