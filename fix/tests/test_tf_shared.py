"""Tests for fix's four shared-cover fields: ``shared``, ``shared small``,
``shared small unfound`` and ``coverless``; and for ``small unfound`` beside them.

Each album shows one field at 1 and the others at 0, read from the scan taken after the
art step and from find's outcome; an album whose tracks all carry one cover shows all
four at 0. One cover on every track, under the minimum with none better found, is
``small unfound`` instead. Albums are built in a temporary folder and the network is a
`FakeFetch`.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from typing import Any, Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import fix_case  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - on sys.path through fix_case
import ta_find  # noqa: E402 - on sys.path through fix_case
import tf_steps  # noqa: E402 - on sys.path through fix_case
from fix_case import FixCase, zero_counts  # noqa: E402 - beside this module

#: The exit code of a fix with no error.
_OK: Final = 0
#: The exit code of a fix in which a step failed.
_ERRORS: Final = 1
#: A cover the rules accept as it is: square, metadata-free, inside every limit.
_FINE: Final = af.jpeg_bytes(1000, 1000)
#: Another acceptable cover, differing from `_FINE` only in its color.
_OTHER: Final = af.jpeg_bytes(1000, 1000, color=(40, 40, 200))
#: A square cover under the rules' 900 px minimum.
_SMALL: Final = af.jpeg_bytes(500, 500)
#: A cover under the minimum and a little off square, inside the rules' ask ratio.
_SMALL_OFF_SQUARE: Final = af.jpeg_bytes(500, 505)
#: A front cover no image reader accepts, like the sample album's stand-in.
_UNREADABLE: Final = b"\xff\xd8\xff\xe0 not a real image"
#: The four fields' JSON keys, in the counts line's order: their counts-line names.
_JSON_KEYS: Final = ("shared", "shared small", "shared small unfound", "coverless")


def _found_fetch() -> af.FakeFetch:
    """A network whose Deezer search finds one square cover over the minimum."""
    return af.FakeFetch(
        {
            fix_case.DEEZER: fix_case.deezer_reply(),
            fix_case.COVER_URL: af.jpeg_bytes(1400, 1400),
        }
    )


class SharedCoverTest(FixCase):
    """A cover most tracks share, at or over the minimum, that some track lacks."""

    def test_a_bare_track_beside_a_shared_cover_counts_shared(self) -> None:
        self.clean_track(_FINE)
        self.track("02.mp3", cover=None)
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(shared=1))

    def test_a_track_with_another_cover_counts_shared(self) -> None:
        self.clean_track(_FINE)
        self.track("02.mp3", cover=_FINE)
        self.track("03.mp3", cover=_OTHER)
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(shared=1))

    def test_every_track_with_one_cover_counts_none_of_the_four(self) -> None:
        self.clean_track(_FINE)
        self.track("02.mp3", cover=_FINE)
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts())


class SharedSmallTest(FixCase):
    """A shared cover under the minimum: find's outcome decides the field."""

    def test_a_small_shared_cover_with_a_found_one_counts_shared_small(self) -> None:
        self.clean_track(_SMALL)
        self.track("02.mp3", cover=None)
        code, out, err = self.run_fix(fetch=_found_fetch())
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(proposed=1, shared_small=1))

    def test_a_small_shared_cover_with_none_found_counts_unfound(self) -> None:
        self.clean_track(_SMALL)
        self.track("02.mp3", cover=None)
        code, out, err = self.run_fix(fetch=af.FakeFetch({}))
        self.assertEqual(code, _OK, err)
        # One problem, counted once: `no cover found` leaves it to this field.
        self.assertEqual(self.counts(out), zero_counts(shared_small_unfound=1))

    def test_a_small_shared_cover_with_no_query_counts_unfound(self) -> None:
        (self.album / "folder.jpg").write_bytes(_SMALL)
        pictures = [(fix_case.FRONT, "image/jpeg", _SMALL, "")]
        af.write_mp3_with_pictures(self.album / "01.mp3", pictures, frames={})
        af.write_mp3_with_pictures(self.album / "02.mp3", [], frames={})
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.record()["find"], "no_query")
        # One problem, counted once: `no cover found` leaves it to this field.
        self.assertEqual(self.counts(out), zero_counts(shared_small_unfound=1))

    def test_a_failed_find_counts_shared_small_unfound(self) -> None:
        self.clean_track(_SMALL)
        self.track("02.mp3", cover=None)
        failing = mock.patch.object(ta_find, "find_album", side_effect=OSError("down"))
        with failing:
            code, out, _err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertEqual(
            self.counts(out), zero_counts(errors=1, shared_small_unfound=1)
        )


class SmallUnfoundTest(FixCase):
    """One cover on every track, under the minimum: its own field, never ``shared``'s."""

    def small_on_every_track(self, cover: bytes = _SMALL) -> None:
        """Two tracks and the sidecar, all carrying *cover*."""
        self.clean_track(cover)
        self.track("02.mp3", cover=cover)

    def test_none_found_counts_small_unfound_and_not_no_cover_found(self) -> None:
        self.small_on_every_track()
        code, out, err = self.run_fix(fetch=af.FakeFetch({}))
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.record()["find"], "nothing_found")
        self.assertEqual(self.counts(out), zero_counts(small_unfound=1))

    def test_no_query_counts_small_unfound(self) -> None:
        (self.album / "folder.jpg").write_bytes(_SMALL)
        pictures = [(fix_case.FRONT, "image/jpeg", _SMALL, "")]
        for name in ("01.mp3", "02.mp3"):
            af.write_mp3_with_pictures(self.album / name, pictures, frames={})
        code, out, err = self.run_fix()
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.record()["find"], "no_query")
        self.assertEqual(self.counts(out), zero_counts(small_unfound=1))

    def test_a_failed_find_counts_its_error_and_small_unfound(self) -> None:
        # As `shared small unfound` does: a failed find found nothing either.
        self.small_on_every_track()
        failing = mock.patch.object(ta_find, "find_album", side_effect=OSError("down"))
        with failing:
            code, out, _err = self.run_fix()
        self.assertEqual(code, _ERRORS)
        self.assertEqual(self.counts(out), zero_counts(errors=1, small_unfound=1))

    def test_a_found_cover_counts_proposed_alone(self) -> None:
        self.small_on_every_track()
        code, out, err = self.run_fix(fetch=_found_fetch())
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(proposed=1))

    def test_a_small_cover_off_square_counts_both(self) -> None:
        self.small_on_every_track(_SMALL_OFF_SQUARE)
        code, out, err = self.run_fix(fetch=af.FakeFetch({}))
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(square=1, small_unfound=1))


class CoverlessTest(FixCase):
    """No track carries a front cover."""

    def test_an_album_with_no_cover_counts_coverless(self) -> None:
        self.track(cover=None)
        self.track("02.mp3", cover=None)
        code, out, err = self.run_fix(fetch=af.FakeFetch({}))
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(not_found=1, coverless=1))

    def test_tracks_agreeing_on_an_unreadable_cover_count_coverless(self) -> None:
        self.track(cover=_UNREADABLE)
        self.track("02.mp3", cover=_UNREADABLE)
        code, out, err = self.run_fix(fetch=af.FakeFetch({}))
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(coverless=1))

    def test_every_track_unreadable_at_the_scan_counts_coverless(self) -> None:
        self.clean_track(_FINE)
        self.track("02.mp3", cover=_FINE)
        scan = tf_steps._scan  # noqa: SLF001 - wrapped to break the tracks first

        def scan_broken(fixing: Any, rules: Any) -> object:
            for track in self.album.glob("*.mp3"):
                track.write_bytes(b"not an mp3")
            return scan(fixing, rules)

        with mock.patch.object(tf_steps, "_scan", scan_broken):
            _code, out, _err = self.run_fix()
        counts = self.counts(out)
        self.assertIn("coverless 1", counts)
        for field in ("shared", "shared small", "shared small unfound"):
            self.assertIn(f"{field} 0 ·", counts)

    def test_an_unreadable_shared_cover_counts_coverless(self) -> None:
        self.track(cover=_UNREADABLE)
        self.track("02.mp3", cover=None)
        code, out, err = self.run_fix(fetch=af.FakeFetch({}))
        self.assertEqual(code, _OK, err)
        self.assertEqual(self.counts(out), zero_counts(coverless=1))


class SharedJsonTest(FixCase):
    """The JSON report carries the four as integers, keyed by their counts-line names."""

    def test_json_names_the_four_with_their_values(self) -> None:
        self.clean_track(_SMALL)
        self.track("02.mp3", cover=None)
        code, out, err = self.run_fix("--json", fetch=af.FakeFetch({}))
        self.assertEqual(code, _OK, err)
        counts = json.loads(out)["counts"]
        self.assertEqual([counts[key] for key in _JSON_KEYS], [0, 0, 1, 0])
        self.assertNotIn("shared_small_unfound", counts)
        keys = list(counts)
        start = keys.index("no cover found") + 1
        self.assertEqual(keys[start : start + len(_JSON_KEYS)], list(_JSON_KEYS))


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
