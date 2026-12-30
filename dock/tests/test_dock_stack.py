"""D5's undo stack and Square cover, with real runs of the manifest's commands.

Each album is a temporary one `dock_case` builds; each offer is decided from the
manifest's rules on the values the kit reads from the previous run's real stdout.
"""

from __future__ import annotations

import json
import sys
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar, Final

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

import dock_case  # noqa: E402, F401 - beside this file; puts the kit and tools on sys.path

import dock  # noqa: E402 - on sys.path through dock_case
import dk_manifest  # noqa: E402 - on sys.path through dock_case
import dk_stream  # noqa: E402 - on sys.path through dock_case
from dock_case import (  # noqa: E402 - beside this file; it puts the kit on sys.path
    BIG_SIDE,
    NEAR_SQUARE,
    NOTHING_IN_ART,
    NOTHING_IN_TAGS,
    PICTURE_CHANGES,
    TRACKS,
    UNDO_ART_FIRST,
    AlbumCase,
    Ran,
    build_album,
    digests,
    jpeg,
    offer,
    value_at,
)

#: The stages an art action names before its first track.
_STAGES: Final = ("Checking the cover", "Preparing the cover")
#: The two undos, in button order.
_UNDOS: Final = ("undo-art", "undo-tags")
#: Undo art's and Undo tags' offers on each row of the stack, as D5 rules: Undo tags
#: waits, saying why, until Undo art has emptied the art half.
_D5_UNDOS: Final = [
    (None, UNDO_ART_FIRST),
    (None, UNDO_ART_FIRST),
    (None, UNDO_ART_FIRST),
    ("Undo tags first", None),
    (NOTHING_IN_ART, NOTHING_IN_TAGS),
]


def _mutated(change: Callable[[dict[str, Any]], object]) -> dk_manifest.Manifest:
    """The real manifest with *change* applied to its JSON, parsed by the kit."""
    document = json.loads(dock.MANIFEST.read_text(encoding="utf-8"))
    change(document)
    return dk_manifest.parse_manifest(document, dock.MANIFEST.parent)


class StackTest(AlbumCase):
    """D5 with real runs on one album: Fix, Shrink, Undo art twice, then Undo tags."""

    #: Each step: the action run, offered by the previous row's values.
    steps: ClassVar[tuple[str, ...]] = (
        "run",
        "shrink",
        "undo-art",
        "undo-art",
        "undo-tags",
    )
    runs: ClassVar[list[Ran]]
    album: ClassVar[Path]
    before: ClassVar[dict[str, str]]
    after: ClassVar[dict[str, str]]

    @classmethod
    def setUpClass(cls) -> None:
        """Build the album and walk the whole stack once, keeping every run."""
        super().setUpClass()
        cls.album = cls.root / "Stack Album"
        build_album(cls.album, jpeg((BIG_SIDE, BIG_SIDE)))
        cls.before = digests(cls.album)
        cls.runs = [cls.run_action(name, cls.album) for name in cls.steps]
        cls.after = digests(cls.album)

    def reason(self, name: str, step: int) -> str | None:
        """*name*'s offer on the row of step *step*."""
        ran = self.runs[step]
        return offer(self.manifest, name, ran.name, ran.values)

    def undos(self, manifest: dk_manifest.Manifest) -> list[tuple[str | None, ...]]:
        """Undo art's and Undo tags' offers under *manifest* on each row of the stack."""
        return [
            tuple(offer(manifest, name, ran.name, ran.values) for name in _UNDOS)
            for ran in self.runs
        ]

    def test_the_undo_offers_along_the_stack_are_d5s(self) -> None:
        self.assertEqual(self.undos(self.manifest), _D5_UNDOS)

    def test_without_its_cause_undo_tags_would_not_say_undo_art_first(self) -> None:
        # The check above fails if the manifest loses Undo tags' `because`.
        rules = _mutated(
            lambda d: d["actions"]["undo-tags"]["offer_when"].pop("because")
        )
        walked = self.undos(rules)
        self.assertNotEqual(walked, _D5_UNDOS)
        self.assertEqual(walked[0], (None, NOTHING_IN_TAGS))

    def test_without_its_rule_undo_tags_would_be_offered_too_early(self) -> None:
        # The check above fails if Undo tags is offered while an art run is in place.
        rules = _mutated(lambda d: d["actions"]["undo-tags"].pop("offer_when"))
        walked = self.undos(rules)
        self.assertNotEqual(walked, _D5_UNDOS)
        self.assertEqual(walked[0], (None, None))

    def test_the_runs_read_the_rules_where_a_drop_reads_them(self) -> None:
        # Only the home's .config/tagsmith/rules.toml sets the limit the cover is over.
        self.assertNotIn("XDG_CONFIG_HOME", self.env)
        self.assertEqual(self.rules, self.root / ".config" / "tagsmith" / "rules.toml")
        self.assertEqual(self.runs[0].values["shrink"], "1")

    def test_every_step_exits_0(self) -> None:
        self.assertEqual([ran.code for ran in self.runs], [0] * len(self.steps))

    def test_each_step_is_offered_by_the_previous_rows_values(self) -> None:
        for step, name in enumerate(self.steps[1:]):
            with self.subTest(step=step + 1, action=name):
                self.assertIsNone(self.reason(name, step))

    def test_an_oversized_cover_alone_needs_no_review(self) -> None:
        # D2: a cover over the size limit is fine; Shrink stays offered, uncounted.
        self.assertEqual(self.runs[0].summary, "2 tag changes, folder.jpg added")

    def test_fix_album_offers_undo_art_and_grays_undo_tags_saying_why(self) -> None:
        self.assertIsNone(self.reason("undo-art", 0))
        self.assertEqual(self.reason("undo-tags", 0), UNDO_ART_FIRST)

    def test_fix_album_offers_shrink_and_grays_the_rest(self) -> None:
        offered = [n for n in PICTURE_CHANGES if self.reason(n, 0) is None]
        self.assertEqual(offered, ["shrink"])

    def test_shrink_reads_its_counts_and_keeps_undo_tags_grayed(self) -> None:
        self.assertEqual(self.runs[1].summary, "2 changed, 0 errors")
        self.assertEqual(self.reason("undo-tags", 1), UNDO_ART_FIRST)

    def test_the_first_undo_art_leaves_the_fix_albums_art_run(self) -> None:
        self.assertEqual(self.runs[2].summary, "2 tracks restored, 0 errors")
        self.assertEqual(self.reason("undo-tags", 2), UNDO_ART_FIRST)

    def test_the_undo_art_row_that_empties_the_art_offers_undo_tags(self) -> None:
        self.assertEqual(self.reason("undo-art", 3), "Undo tags first")
        self.assertIsNone(self.reason("undo-tags", 3))

    def test_after_undo_tags_both_undos_say_nothing_is_left(self) -> None:
        self.assertEqual(self.runs[4].summary, "2 tracks restored, 0 errors")
        self.assertEqual(self.reason("undo-art", 4), NOTHING_IN_ART)
        self.assertEqual(self.reason("undo-tags", 4), NOTHING_IN_TAGS)

    def test_the_stack_puts_the_album_back_byte_for_byte(self) -> None:
        self.assertEqual(self.after, self.before)

    def progress(self, step: int) -> list[str]:
        """The running text the strip shows for each progress line of step *step*."""
        ran = self.runs[step]
        spec = self.manifest.actions[ran.name].progress
        assert spec is not None  # narrows: Fix album and Shrink cover name one
        shown = (
            dk_stream.progress_text(spec, line) for line in ran.stdout.splitlines()
        )
        return [text for text in shown if text is not None]

    def test_fix_albums_progress_names_each_half(self) -> None:
        # Only the tag half rewrote tracks; the art half wrote the sidecar alone.
        self.assertEqual(
            self.progress(0), ["tags: track 1 of 2", "tags: track 2 of 2", *_STAGES]
        )

    def test_shrinks_progress_counts_its_tracks(self) -> None:
        self.assertEqual(self.progress(1), [*_STAGES, "track 1 of 2", "track 2 of 2"])

    def test_each_progress_line_draws_a_bar(self) -> None:
        spec = self.manifest.actions["run"].progress
        assert spec is not None  # narrows: Fix album names one
        reading = dk_stream.read_progress(spec, "art: track 3 of 12")
        assert reading is not None  # narrows: the line is progress
        self.assertEqual((reading.values["done"], reading.values["total"]), ("3", "12"))

    def test_every_run_names_a_record_its_tracks_guide_reads(self) -> None:
        for ran in self.runs:
            with self.subTest(action=ran.name):
                assert ran.record is not None, ran.stdout
                record = json.loads((self.album / ran.record).read_text("utf-8"))
                guide = self.manifest.actions[ran.name].tracks or self.manifest.tracks
                assert guide is not None  # narrows: every action has one
                self.assertEqual(
                    value_at(record, guide.schema_field), guide.schema_value
                )
                rows = value_at(record, guide.list_field)
                names = {value_at(row, guide.name_field) for row in rows}
                self.assertEqual(names, set(TRACKS))
                for row in rows:
                    outcome = value_at(row, guide.outcome_field)
                    self.assertIn(outcome, guide.outcomes)
                    for _title, path in guide.detail_fields:
                        self.assertIsNotNone(value_at(row, path))


class SquareTest(AlbumCase):
    """A cover a few pixels from square: Fix album offers Square cover, and it runs."""

    def test_fix_album_offers_square_and_square_runs(self) -> None:
        album = self.root / "Square Album"
        build_album(album, jpeg(NEAR_SQUARE))
        fixed = self.run_action("run", album)
        self.assertEqual(fixed.code, 0, fixed.stdout)
        offered = [
            n
            for n in PICTURE_CHANGES
            if offer(self.manifest, n, "run", fixed.values) is None
        ]
        self.assertEqual(offered, ["square"])
        squared = self.run_action("square", album)
        self.assertEqual(squared.code, 0, squared.stdout)
        self.assertEqual(squared.summary, "2 changed, 0 errors")
        self.assertIsNone(offer(self.manifest, "undo-art", "square", squared.values))


if __name__ == "__main__":  # pragma: no cover - the suite's direct entry point
    unittest.main()
