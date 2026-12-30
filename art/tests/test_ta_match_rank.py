"""Tests for name matching and choosing among measured candidates."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

settings.register_profile("tagsmith_ta_match", derandomize=True, deadline=None)
settings.load_profile("tagsmith_ta_match")

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import ta_match  # noqa: E402 - import follows the src sys.path bootstrap
import ta_rank  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import (  # noqa: E402 - import follows the src sys.path bootstrap
    Candidate,
    ImageFormat,
    ImageInfo,
    MatchKind,
    Measured,
    Query,
    SourceName,
)

_QUERY = Query(
    artist="The Example Band", album="First Record!", year=None, track_count=10
)


def _cand(
    album: str, artist: str = "Example Band", source: SourceName = SourceName.CAA
) -> Candidate:
    return Candidate(
        source=source, artist=artist, album=album, image_url="https://x.example/a.jpg"
    )


def _measured(
    w: int, h: int, source: SourceName, kind: MatchKind = MatchKind.EXACT
) -> Measured:
    info = ImageInfo(ImageFormat.JPEG, w, h, 1, False, False)
    return Measured(
        candidate=_cand("First Record", source=source), kind=kind, info=info, data=b""
    )


class MatchTest(unittest.TestCase):
    def test_normalize_folds_case_punctuation_and_a_leading_the(self) -> None:
        self.assertEqual(ta_match.normalize_name("The  Example-Band!"), "example band")
        self.assertEqual(ta_match.normalize_name("The"), "the")
        self.assertEqual(ta_match.normalize_name("Ｆｉｒｓｔ"), "first")

    def test_exact_edition_and_no_match(self) -> None:
        self.assertIs(
            ta_match.match_kind(_QUERY, _cand("first record")), MatchKind.EXACT
        )
        self.assertIs(
            ta_match.match_kind(_QUERY, _cand("First Record (2011 Remaster)")),
            MatchKind.EDITION,
        )
        self.assertIs(
            ta_match.match_kind(_QUERY, _cand("First Record Deluxe")), MatchKind.EDITION
        )
        self.assertIsNone(ta_match.match_kind(_QUERY, _cand("Second Record")))
        self.assertIsNone(ta_match.match_kind(_QUERY, _cand("First Record Live")))
        self.assertIsNone(
            ta_match.match_kind(_QUERY, _cand("First Record", artist="Other"))
        )

    def test_edition_difference_in_either_direction_is_another_edition(self) -> None:
        tagged = Query(
            artist="Example Band",
            album="First Record (Remastered)",
            year=None,
            track_count=1,
        )
        self.assertIs(
            ta_match.match_kind(tagged, _cand("First Record")), MatchKind.EDITION
        )
        dated = Query(
            artist="Example Band",
            album="First Record (2011 Remaster)",
            year=None,
            track_count=1,
        )
        self.assertIs(
            ta_match.match_kind(dated, _cand("First Record (2015 Remaster)")),
            MatchKind.EDITION,
        )
        self.assertIsNone(ta_match.match_kind(tagged, _cand("First Record Live")))

    def test_years_alone_or_an_empty_core_are_no_match(self) -> None:
        year = Query(artist="Band", album="1999", year=None, track_count=1)
        self.assertIsNone(ta_match.match_kind(year, _cand("2000", artist="Band")))
        plain = Query(artist="Band", album="Album", year=None, track_count=1)
        self.assertIsNone(
            ta_match.match_kind(plain, _cand("Album 1999", artist="Band"))
        )

    def test_an_edition_word_the_tags_hold_is_not_an_edition(self) -> None:
        query = Query(artist="Band", album="Deluxe", year=None, track_count=1)
        self.assertIs(
            ta_match.match_kind(query, _cand("Deluxe", artist="Band")), MatchKind.EXACT
        )

    def test_an_edition_word_with_other_changed_words_is_no_match(self) -> None:
        self.assertIsNone(ta_match.match_kind(_QUERY, _cand("Second Record Deluxe")))

    @given(st.text(max_size=80))
    def test_fuzz_normalize_name(self, text: str) -> None:
        out = ta_match.normalize_name(text)
        self.assertEqual(out, out.strip())
        self.assertNotIn("  ", out)
        self.assertTrue(all(char.isalnum() or char == " " for char in out))


class RankTest(unittest.TestCase):
    def test_nearest_square_then_pixels_then_source_order(self) -> None:
        square_small = _measured(1200, 1200, SourceName.DEEZER)
        oblong_big = _measured(3000, 2900, SourceName.APPLE)
        square_big = _measured(1400, 1400, SourceName.DISCOGS)
        tie = _measured(1400, 1400, SourceName.CAA)
        choice = ta_rank.choose([square_small, oblong_big, square_big, tie], 1000)
        assert choice is not None
        self.assertIs(choice.best, tie)
        self.assertFalse(choice.below_min)
        self.assertEqual(len(choice.others), 3)

    def test_exact_before_edition(self) -> None:
        edition = _measured(1500, 1500, SourceName.APPLE, MatchKind.EDITION)
        exact = _measured(1000, 1000, SourceName.DEEZER)
        choice = ta_rank.choose([edition, exact], 1000)
        assert choice is not None
        self.assertIs(choice.best, exact)

    def test_none_at_the_minimum_takes_the_largest_and_says_so(self) -> None:
        small = _measured(500, 500, SourceName.APPLE)
        larger = _measured(640, 640, SourceName.DEEZER)
        choice = ta_rank.choose([small, larger], 1000)
        assert choice is not None
        self.assertIs(choice.best, larger)
        self.assertTrue(choice.below_min)
        self.assertEqual(
            ta_rank.below_min_message(choice, 1000),
            "no candidate at 1000; the largest is 640 by 640, from Deezer",
        )

    def test_the_largest_under_the_minimum_wins_even_an_edition(self) -> None:
        edition = _measured(900, 900, SourceName.APPLE, MatchKind.EDITION)
        exact = _measured(800, 800, SourceName.DEEZER)
        choice = ta_rank.choose([edition, exact], 1000)
        assert choice is not None
        self.assertIs(choice.best, edition)
        self.assertTrue(choice.below_min)

    def test_nothing_measured_is_none(self) -> None:
        self.assertIsNone(ta_rank.choose([], 1000))

    def test_to_measure_keeps_three_per_source_exact_first(self) -> None:
        matched = [(_cand(f"e{i}"), MatchKind.EDITION) for i in range(2)]
        matched += [(_cand(f"x{i}"), MatchKind.EXACT) for i in range(3)]
        matched += [(_cand("d", source=SourceName.DEEZER), MatchKind.EXACT)]
        chosen = ta_rank.to_measure(matched)
        caa = [c.album for c, _k in chosen if c.source is SourceName.CAA]
        self.assertEqual(caa, ["x0", "x1", "x2"])
        self.assertEqual(len(chosen), 4)
