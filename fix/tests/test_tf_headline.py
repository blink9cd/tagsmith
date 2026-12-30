"""Tests for the line a finished Fix album row reads, and what the record calls a change.

A strip changes a file and never its picture, so the row must say which: these run whole
fixes on albums drawn in memory. No socket opens; every name is invented.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import fix_case  # noqa: E402 - beside this module
import art_fixtures as af  # noqa: E402 - on sys.path through fix_case
import ta_image  # noqa: E402 - on sys.path through fix_case
import tf_headline  # noqa: E402 - on sys.path through fix_case
from fix_case import FixCase  # noqa: E402 - beside this module
from ta_types import ImageRefusedError  # noqa: E402 - on sys.path through fix_case

_FINE: Final = af.jpeg_bytes(1000, 1000)
_NOTED: Final = af.png_bytes(1000, 1000, text="note")
_PNG: Final = "image/png"


class NotedCase(FixCase):
    """An album whose cover may hold metadata to strip."""

    def noted(self, name: str = "01.mp3", *, tenc: bool = False) -> None:
        """A track whose cover holds metadata, with the matching sidecar."""
        (self.album / "folder.png").write_bytes(_NOTED)
        self.track(name, _NOTED, mime=_PNG, tenc=tenc)


class HeadlineTest(NotedCase):
    """The counts line's `result`, only with `--progress-lines`."""

    def headline(self) -> str:
        """The result of a fix run as the Dock app runs it."""
        _code, out, _err = self.run_fix("--progress-lines")
        return out.splitlines()[-1].partition(" · result ")[2]

    def test_a_strip_says_the_picture_is_unchanged(self) -> None:
        self.noted()
        self.assertEqual(self.headline(), "Cover metadata removed, picture unchanged")

    def test_a_square_is_a_suggestion_and_a_shrink_is_not_counted(self) -> None:
        cover = af.png_bytes(3600, 3639, text="note")
        (self.album / "folder.png").write_bytes(cover)
        self.track(cover=cover, mime=_PNG)
        self.assertEqual(
            self.headline(),
            "Cover metadata removed, picture unchanged. 1 suggestion",
        )

    def test_tags_and_a_strip_are_both_named(self) -> None:
        self.noted(tenc=True)
        self.assertEqual(
            self.headline(),
            "1 tag change, cover metadata removed, picture unchanged",
        )

    def test_a_new_sidecar_is_named(self) -> None:
        self.track(cover=_FINE)
        self.assertEqual(self.headline(), "folder.jpg added")

    def test_an_extra_cover_is_named(self) -> None:
        self.rules.write_text(
            fix_case.RULES_TEXT + 'fix = ["remove_extra_images"]\n',
            encoding="utf-8",
            newline="\n",
        )
        (self.album / "folder.jpg").write_bytes(_FINE)
        af.write_mp3_with_pictures(
            self.album / "01.mp3",
            [(3, "image/jpeg", _FINE, ""), (4, "image/jpeg", _FINE, "back")],
            frames=dict(fix_case.TAGS),
        )
        self.assertEqual(self.headline(), "Extra covers removed, picture unchanged")

    def test_a_removal_that_changed_the_cover_claims_no_unchanged_picture(self) -> None:
        # Both tracks share the second front; each keeps its own first, so the cover moves.
        self.rules.write_text(
            fix_case.RULES_TEXT + 'fix = ["remove_extra_images"]\n',
            encoding="utf-8",
            newline="\n",
        )
        shared = af.jpeg_bytes(1000, 1000, color=(10, 200, 10))
        for name, color in (("01.mp3", (200, 10, 10)), ("02.mp3", (10, 10, 200))):
            own = af.jpeg_bytes(1000, 1000, color=color)
            af.write_mp3_with_pictures(
                self.album / name,
                [(3, "image/jpeg", own, ""), (3, "image/jpeg", shared, "b")],
                frames=dict(fix_case.TAGS),
            )
        result = self.headline()
        self.assertTrue(result.startswith("Extra covers removed"), result)
        self.assertNotIn("unchanged", result)
        media = self.record()["media"]
        self.assertNotEqual(media["before"], media["after"])

    def test_a_fix_whose_art_step_never_ran_names_the_tags_alone(self) -> None:
        self.assertEqual(
            tf_headline.headline({"tags changed": 2}, None, same_picture=False),
            "2 tag changes",
        )

    def test_every_count_that_asks_for_a_decision_is_to_review(self) -> None:
        self.clean_track(_FINE)
        _code, out, _err = self.run_fix()
        for name in (
            "square big",
            "proposed",
            "proposed big",
            "no cover found",
            "shared",
            "shared small",
            "shared small unfound",
            "small unfound",
        ):
            with self.subTest(count=name):
                self.assertIn(f" · {name} 0", self.counts(out))  # a count Fix writes
                self.assertEqual(tf_headline.left_over({name: 1}), "1 to review")

    def test_a_clean_album_changed_nothing(self) -> None:
        self.clean_track(_FINE)
        self.assertEqual(self.headline(), "Nothing changed")

    def test_what_needs_a_decision_is_to_review(self) -> None:
        self.track()
        self.assertEqual(self.headline(), "Nothing changed. 1 to review")

    def test_errors_come_first(self) -> None:
        counts = {"errors": 2, "square": 1, "no cover found": 1}
        self.assertEqual(
            tf_headline.left_over(counts), "2 errors, 1 to review, 1 suggestion"
        )

    def test_without_the_flag_the_counts_line_is_as_it_was(self) -> None:
        self.noted()
        _code, out, _err = self.run_fix()
        self.assertNotIn("result", self.counts(out))


class RecordWordsTest(NotedCase):
    """What the record says of a change that left the picture alone."""

    def test_a_stripped_track_says_so_and_names_one_picture(self) -> None:
        self.noted()
        self.run_fix()
        record = self.record()
        (track,) = record["tracks"]
        self.assertEqual(
            (track["art"], track["outcome"]), ("metadata removed", "changed")
        )
        self.assertEqual(record["media"], {"before": "after.png", "after": "after.png"})

    def test_a_picture_that_cannot_be_compared_keeps_the_pair(self) -> None:
        self.noted()
        real = ta_image.same_pixels
        calls: list[int] = []

        def refuse_last(left: bytes, right: bytes) -> bool:
            calls.append(1)
            if len(calls) == 1:  # the strip's own proof
                return real(left, right)
            raise ImageRefusedError("unreadable")

        with mock.patch.object(ta_image, "same_pixels", refuse_last):
            code, _out, err = self.run_fix()
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(
            self.record()["media"], {"before": "before.png", "after": "after.png"}
        )


class StageTest(FixCase):
    """The stages with no track to count are named as they begin."""

    def test_the_cover_is_checked_then_prepared_then_written(self) -> None:
        self.track(cover=_NOTED, mime=_PNG)
        _code, out, _err = self.run_fix("--progress-lines")
        lines = out.splitlines()
        order = [
            lines.index("Checking the cover"),
            lines.index("Preparing the cover"),
            lines.index("art: track 1 of 1"),
        ]
        self.assertEqual(order, sorted(order))


if __name__ == "__main__":
    unittest.main()
