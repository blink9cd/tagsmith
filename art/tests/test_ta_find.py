"""Tests for `find`, end to end at the fake fetch seam."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import run_lock  # noqa: E402 - on sys.path through ta_located
import ta_find  # noqa: E402 - import follows the src sys.path bootstrap
import ta_proposal  # noqa: E402 - import follows the src sys.path bootstrap
from ta_rules import ArtRules  # noqa: E402 - import follows the src sys.path bootstrap
from ta_sources_config import SourcesConfig  # noqa: E402
from ta_types import (  # noqa: E402
    AlbumTags,
    CropKind,
    Query,
    Secret,
    SourceName,
    SourceUnavailableError,
    StripUnavailableError,
)

_TAGS = {"TPE2": "Example Band", "TALB": "First Record", "TDRC": "2001"}
_RULES = ArtRules(min_px=40, max_px=400)
_DEEZER = "https://api.deezer.com/"
_QUERY = Query("Example Band", "First Record", 2001, 1)
_SECRET = "tok-should-never-leak"


def _only(*on: SourceName, token: str | None = None) -> SourcesConfig:
    return SourcesConfig(
        enabled={s: s in on for s in SourceName},
        discogs_token=Secret(token) if token else None,
    )


_ONLY_DEEZER = _only(SourceName.DEEZER)


def _deezer(*covers: tuple[str, str]) -> bytes:
    rows = [
        {
            "title": title,
            "artist": {"name": "Example Band"},
            "cover_xl": url,
            "nb_tracks": 1,
        }
        for title, url in covers
    ]
    return json.dumps({"data": rows}).encode()


def _no_jpegtran(_argv: object, _stdin: bytes, _timeout: float) -> bytes:
    raise AssertionError("not needed")


def _wiring(fetch: af.FakeFetch) -> ta_find.FindWiring:
    return ta_find.FindWiring(
        fetch=fetch,
        run=_no_jpegtran,
        which=lambda _n: None,
        acquire_lock=run_lock.acquire,
        now=lambda: datetime(2026, 12, 14, tzinfo=UTC),
        version="0.0.0",
    )


_MBID = "12345678-1234-1234-1234-123456789abc"
_MUSICBRAINZ = "https://musicbrainz.org/ws/2/release/"
_CAA_FRONT = f"https://coverartarchive.org/release/{_MBID}/front"


def _caa_release() -> bytes:
    row = {
        "id": _MBID,
        "title": "First Record",
        "artist-credit": [{"name": "Example Band"}],
    }
    return json.dumps({"releases": [row]}).encode()


class FindTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.album = Path(self._tmp.name).resolve() / "First Record"
        self.album.mkdir()
        af.write_mp3_with_pictures(self.album / "01.mp3", [], frames=_TAGS)

    def test_the_contact_goes_only_to_musicbrainz_and_the_cover_art_archive(
        self,
    ) -> None:
        fetch = af.FakeFetch(
            {
                _MUSICBRAINZ: _caa_release(),
                _CAA_FRONT: af.jpeg_bytes(60, 60),
                _DEEZER: _deezer(("First Record", "https://img.example/a.jpg")),
                "https://img.example/a.jpg": af.jpeg_bytes(50, 50),
            }
        )
        config = SourcesConfig(
            enabled={s: s in (SourceName.CAA, SourceName.DEEZER) for s in SourceName},
            contact="<contact>",
        )
        ta_find.find_album(self.album, _RULES, config, _wiring(fetch))
        agents = {url: headers["User-Agent"] for url, headers, _l in fetch.calls}
        self.assertEqual(len(agents), 4)
        for url, agent in agents.items():
            asks = url.startswith((_MUSICBRAINZ, _CAA_FRONT))
            self.assertEqual("<contact>" in agent, asks, url)

    def test_the_best_square_cover_is_proposed(self) -> None:
        fetch = af.FakeFetch(
            {
                _DEEZER: _deezer(
                    ("First Record", "https://img.example/a.jpg"),
                    ("First Record (Deluxe)", "https://img.example/b.jpg"),
                    ("Other Record", "https://img.example/c.jpg"),
                ),
                "https://img.example/a.jpg": af.jpeg_bytes(60, 60),
                "https://img.example/b.jpg": af.jpeg_bytes(90, 90),
            }
        )
        report = ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        self.assertIs(report.outcome, ta_find.FindOutcome.PROPOSED)
        assert report.proposal is not None
        self.assertEqual(report.proposal.image_url, "https://img.example/a.jpg")
        got = ta_proposal.read_proposal(self.album)
        assert got is not None
        self.assertEqual(list(got[1]), ["proposal.jpg"])
        self.assertNotIn("https://img.example/c.jpg", [c[0] for c in fetch.calls])
        # The winner's downloaded bytes are reused: each image is fetched once.
        urls = [c[0] for c in fetch.calls]
        self.assertEqual(urls.count("https://img.example/a.jpg"), 1)

    def test_other_candidates_are_recorded(self) -> None:
        fetch = af.FakeFetch(
            {
                _DEEZER: _deezer(
                    ("First Record", "https://img.example/a.jpg"),
                    ("First Record (Deluxe)", "https://img.example/b.jpg"),
                ),
                "https://img.example/a.jpg": af.jpeg_bytes(60, 60),
                "https://img.example/b.jpg": af.jpeg_bytes(90, 90),
            }
        )
        report = ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        assert report.proposal is not None
        got = ta_proposal.read_proposal(self.album)
        assert got is not None
        (other,) = got[0].others
        self.assertEqual(other.image_url, "https://img.example/b.jpg")
        self.assertEqual((other.width, other.height), (90, 90))
        self.assertEqual(other.source, SourceName.DEEZER)
        self.assertEqual(other.kind.value, "edition")

    def test_a_big_mismatch_proposes_both_crops(self) -> None:
        fetch = af.FakeFetch(
            {
                _DEEZER: _deezer(("First Record", "https://img.example/a.jpg")),
                "https://img.example/a.jpg": af.jpeg_bytes(100, 80),
            }
        )
        report = ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        assert report.proposal is not None
        self.assertIs(report.proposal.crop, CropKind.CENTER)
        got = ta_proposal.read_proposal(self.album)
        assert got is not None
        self.assertEqual(sorted(got[1]), ["proposal-center.jpg", "proposal-split.jpg"])

    def test_a_square_jpeg_is_proposed_byte_for_byte(self) -> None:
        original = af.jpeg_bytes(60, 60)
        fetch = af.FakeFetch(
            {
                _DEEZER: _deezer(("First Record", "https://img.example/a.jpg")),
                "https://img.example/a.jpg": original,
            }
        )
        ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        got = ta_proposal.read_proposal(self.album)
        assert got is not None
        self.assertEqual(got[1]["proposal.jpg"], original)

    def test_a_square_png_is_rendered_to_jpeg(self) -> None:
        fetch = af.FakeFetch(
            {
                _DEEZER: _deezer(("First Record", "https://img.example/a.png")),
                "https://img.example/a.png": af.png_bytes(60, 60),
            }
        )
        ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        got = ta_proposal.read_proposal(self.album)
        assert got is not None
        self.assertTrue(got[1]["proposal.jpg"].startswith(b"\xff\xd8"))

    def _dirty_fetch(self) -> af.FakeFetch:
        return af.FakeFetch(
            {
                _DEEZER: _deezer(("First Record", "https://img.example/a.jpg")),
                "https://img.example/a.jpg": af.jpeg_bytes(60, 60, exif=True),
            }
        )

    def test_a_square_jpeg_with_metadata_is_stripped(self) -> None:
        clean = af.jpeg_bytes(60, 60)
        wiring = ta_find.FindWiring(
            fetch=self._dirty_fetch(),
            run=lambda _argv, _stdin, _timeout: clean,
            which=lambda _n: "/fake/jpegtran",
            acquire_lock=run_lock.acquire,
            now=lambda: datetime(2026, 12, 14, tzinfo=UTC),
            version="0.0.0",
        )
        ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, wiring)
        got = ta_proposal.read_proposal(self.album)
        assert got is not None
        self.assertEqual(got[1]["proposal.jpg"], clean)

    def test_a_metadata_jpeg_without_jpegtran_fails_with_the_hint(self) -> None:
        with self.assertRaises(StripUnavailableError):
            ta_find.find_album(
                self.album, _RULES, _ONLY_DEEZER, _wiring(self._dirty_fetch())
            )
        self.assertIsNone(ta_proposal.read_proposal(self.album))

    def test_below_the_minimum_is_proposed_and_said(self) -> None:
        fetch = af.FakeFetch(
            {
                _DEEZER: _deezer(("First Record", "https://img.example/a.jpg")),
                "https://img.example/a.jpg": af.jpeg_bytes(20, 20),
            }
        )
        report = ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        self.assertEqual(
            report.below_min,
            "no candidate at 40; the largest is 20 by 20, from Deezer",
        )

    def test_a_good_cover_is_not_searched_unless_forced(self) -> None:
        af.write_mp3_with_pictures(
            self.album / "01.mp3",
            [(3, "image/jpeg", af.jpeg_bytes(60, 60), "")],
            frames=_TAGS,
        )
        fetch = af.FakeFetch({})
        report = ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        self.assertIs(report.outcome, ta_find.FindOutcome.NOT_NEEDED)
        self.assertEqual(fetch.calls, [])
        forced = ta_find.find_album(
            self.album, _RULES, _ONLY_DEEZER, _wiring(fetch), force=True
        )
        self.assertIs(forced.outcome, ta_find.FindOutcome.NOTHING_FOUND)
        self.assertTrue(any("Deezer" in note for note in forced.notes))

    def test_untagged_album_is_not_queried(self) -> None:
        af.write_mp3_with_pictures(self.album / "01.mp3", [])
        report = ta_find.find_album(
            self.album, _RULES, _ONLY_DEEZER, _wiring(af.FakeFetch({}))
        )
        self.assertIs(report.outcome, ta_find.FindOutcome.NO_QUERY)

    def _snapshot(self) -> dict[str, bytes]:
        """Every file in the album but `.proposal` and the lock the run takes."""
        return {
            str(p.relative_to(self.album)): p.read_bytes()
            for p in sorted(self.album.rglob("*"))
            if p.is_file()
            and ".proposal" not in p.relative_to(self.album).parts
            and p.relative_to(self.album).as_posix() != ".tagsmith/lock"
        }

    def test_only_the_proposal_folder_changes(self) -> None:
        before = self._snapshot()
        fetch = af.FakeFetch(
            {
                _DEEZER: _deezer(("First Record", "https://img.example/a.jpg")),
                "https://img.example/a.jpg": af.jpeg_bytes(60, 60),
            }
        )
        ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        after = self._snapshot()
        self.assertEqual(before, after)

    def test_a_dropped_candidate_is_reported_with_its_reason(self) -> None:
        fetch = af.FakeFetch(
            {
                _DEEZER: _deezer(
                    ("Other Record", "https://img.example/c.jpg"),
                    ("First Record", "https://img.example/a.jpg"),
                ),
                "https://img.example/a.jpg": af.jpeg_bytes(60, 60),
            }
        )
        report = ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        self.assertTrue(
            any("Other Record" in n and "does not match" in n for n in report.notes)
        )

    def test_a_failed_download_is_a_note(self) -> None:
        fetch = af.FakeFetch(
            {_DEEZER: _deezer(("First Record", "https://img.example/a.jpg"))}
        )
        report = ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        self.assertIs(report.outcome, ta_find.FindOutcome.NOTHING_FOUND)
        self.assertTrue(any("not measured" in n for n in report.notes))

    def test_matches_past_the_per_source_limit_are_reported(self) -> None:
        names = ["First Record"] + [
            f"First Record ({w})" for w in ("Deluxe", "Remastered", "Expanded")
        ]
        covers = [(n, f"https://img.example/{i}.jpg") for i, n in enumerate(names)]
        replies: dict[str, bytes | BaseException] = {_DEEZER: _deezer(*covers)}
        replies.update({u: af.jpeg_bytes(60, 60) for _n, u in covers})
        report = ta_find.find_album(
            self.album, _RULES, _ONLY_DEEZER, _wiring(af.FakeFetch(replies))
        )
        self.assertIn(
            "Deezer: 1 more matching cover not measured (limit 3)", report.notes
        )

    def test_with_none_at_the_minimum_the_largest_wins_even_an_edition(self) -> None:
        fetch = af.FakeFetch(
            {
                _DEEZER: _deezer(
                    ("First Record", "https://img.example/a.jpg"),
                    ("First Record (Deluxe)", "https://img.example/b.jpg"),
                ),
                "https://img.example/a.jpg": af.jpeg_bytes(20, 20),
                "https://img.example/b.jpg": af.jpeg_bytes(30, 30),
            }
        )
        report = ta_find.find_album(self.album, _RULES, _ONLY_DEEZER, _wiring(fetch))
        assert report.proposal is not None
        self.assertEqual(report.proposal.image_url, "https://img.example/b.jpg")
        self.assertEqual(
            report.below_min,
            "no candidate at 40; the largest is 30 by 30, from Deezer",
        )

    def test_a_malformed_apple_reply_is_a_note(self) -> None:
        fetch = af.FakeFetch({"https://itunes.apple.com/": b"[1, 2]"})
        report = ta_find.find_album(
            self.album, _RULES, _only(SourceName.APPLE), _wiring(fetch)
        )
        self.assertIs(report.outcome, ta_find.FindOutcome.NOTHING_FOUND)
        self.assertTrue(any("Apple" in n for n in report.notes))

    def test_query_for(self) -> None:
        self.assertIsNone(ta_find.query_for(AlbumTags("", "Record", None, 1)))
        query = ta_find.query_for(AlbumTags("Band", "Record", 2001, 3))
        assert query is not None
        self.assertEqual(query.track_count, 3)

    def test_the_discogs_authorization_never_reaches_an_image_host(self) -> None:
        release = {
            "title": "First Record",
            "artists": [{"name": "Example Band"}],
            "images": [{"type": "primary", "uri": "https://img.example/a.jpg"}],
            "tracklist": [{}],
            "year": 2001,
        }
        fetch = af.FakeFetch(
            {
                "https://api.discogs.com/database/search": json.dumps(
                    {"results": [{"id": 7}]}
                ).encode(),
                "https://api.discogs.com/releases/7": json.dumps(release).encode(),
                "https://img.example/a.jpg": af.jpeg_bytes(60, 60),
            }
        )
        config = _only(SourceName.DISCOGS, token=_SECRET)
        report = ta_find.find_album(self.album, _RULES, config, _wiring(fetch))
        self.assertIs(report.outcome, ta_find.FindOutcome.PROPOSED)
        for url, headers, _limit in fetch.calls:
            if "img.example" in url:
                self.assertNotIn("Authorization", headers)
        record = self.album / ".tagsmith-art" / ".proposal" / "proposal.json"
        self.assertNotIn(_SECRET, record.read_text())
        self.assertNotIn(_SECRET, repr(report))


class GatherTest(unittest.TestCase):
    def test_apple_is_asked_when_enabled(self) -> None:
        fetch = af.FakeFetch({})
        matched, notes = ta_find.gather(
            _QUERY, _only(SourceName.APPLE), _RULES, _wiring(fetch)
        )
        self.assertEqual(matched, [])
        self.assertTrue(fetch.calls)
        self.assertTrue(any("Apple" in n for n in notes))

    def test_caa_is_asked_when_enabled(self) -> None:
        fetch = af.FakeFetch({})
        _matched, notes = ta_find.gather(
            _QUERY, _only(SourceName.CAA), _RULES, _wiring(fetch)
        )
        self.assertIn("musicbrainz.org", fetch.calls[0][0])
        self.assertEqual(len(notes), 1)

    def test_discogs_is_never_asked_without_a_token(self) -> None:
        fetch = af.FakeFetch({})
        config = SourcesConfig(enabled={s: s is SourceName.DISCOGS for s in SourceName})
        matched, notes = ta_find.gather(_QUERY, config, _RULES, _wiring(fetch))
        self.assertEqual((matched, notes, fetch.calls), ([], [], []))

    def test_discogs_is_asked_with_a_token_that_stays_in_the_header(self) -> None:
        fetch = af.FakeFetch({})
        config = _only(SourceName.DISCOGS, token=_SECRET)
        _matched, notes = ta_find.gather(_QUERY, config, _RULES, _wiring(fetch))
        url, headers, _limit = fetch.calls[0]
        self.assertIn("api.discogs.com", url)
        self.assertNotIn(_SECRET, url)
        self.assertIn(_SECRET, headers["Authorization"])
        self.assertNotIn(_SECRET, " ".join(notes))

    def test_a_source_with_only_other_albums_says_so(self) -> None:
        fetch = af.FakeFetch(
            {_DEEZER: _deezer(("Other Record", "https://img.example/c.jpg"))}
        )
        matched, notes = ta_find.gather(
            _QUERY, _only(SourceName.DEEZER), _RULES, _wiring(fetch)
        )
        self.assertEqual(matched, [])
        self.assertEqual(notes[-1], "Deezer: no matching album")

    def test_one_source_failing_does_not_stop_the_next(self) -> None:
        fetch = af.FakeFetch(
            {
                "https://itunes.apple.com/": SourceUnavailableError("Apple: down"),
                _DEEZER: _deezer(("First Record", "https://img.example/a.jpg")),
            }
        )
        matched, notes = ta_find.gather(
            _QUERY,
            _only(SourceName.APPLE, SourceName.DEEZER),
            _RULES,
            _wiring(fetch),
        )
        self.assertEqual([c.source for c, _k in matched], [SourceName.DEEZER])
        self.assertEqual(len(notes), 1)
        self.assertIn("Apple", notes[0])


if __name__ == "__main__":
    unittest.main()
