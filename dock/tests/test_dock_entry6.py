"""What the window shows of a run: covers, pictures, changes, notes, and review lines.

These suites check the manifest alone, through the status document the app reads and Fix
album's counts line; `test_dock_entry6_queue.py` reads what it declares in real records.
"""

from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Final

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

import dock_case  # noqa: E402, F401 - beside this file; puts the kit and tools on sys.path

import dk_history  # noqa: E402 - on sys.path through dock_case
import dk_manifest  # noqa: E402 - on sys.path through dock_case
import dk_manifest_fields  # noqa: E402 - on sys.path through dock_case
import dk_status  # noqa: E402 - on sys.path through dock_case
import dock  # noqa: E402 - on sys.path through dock_case
import tf_record  # noqa: E402 - on sys.path through dock_case
from dock_case import (  # noqa: E402 - beside this file
    PICTURE_CHANGES,
    callouts_shown,
    offer,
)

#: Every callout of Fix album: its count, tone, settling action, text and fallback, in the
#: owner's words (his decisions of 2026-12-21).
_CALLOUTS: Final = (
    (
        "square",
        "review",
        "square",
        "Optional: the cover is {off_square_text} off square. Square cover trims it",
        "Optional: the cover is off square. Square cover trims it",
    ),
    (
        "square_big",
        "review",
        "square-center",
        "Embedded cover is {off_square_text} off square: pick Center crop or Split"
        " below",
        "Embedded cover is off square: pick Center crop or Split below",
    ),
    (
        "proposed",
        "review",
        "use-cover",
        "Found a cover: Use this cover applies it",
        None,
    ),
    (
        "proposed_big",
        "review",
        "use-cover-center",
        "Found an off-square cover: pick Found, center crop or Found, split below",
        None,
    ),
    (
        "not_found",
        "review",
        None,
        "No cover found: use Choose cover… to pick an image file",
        None,
    ),
    (
        "shared",
        "review",
        "use-shared-cover",
        "Tracks disagree on their cover: Use shared cover unifies them",
        None,
    ),
    (
        "shared_small",
        "review",
        None,
        "Shared cover is below minimum size: the found cover can replace it",
        None,
    ),
    (
        "shared_small_unfound",
        "review",
        None,
        "Shared cover is below minimum size, and no better one was found",
        None,
    ),
    (
        "small_unfound",
        "review",
        None,
        "Embedded cover is below minimum size, and no better one was found: use"
        " Choose cover… to pick a larger image",
        None,
    ),
    (
        "errors",
        "review",
        None,
        "{errors} {errors:error|errors}: see details below",
        None,
    ),
    (
        "shrink",
        "info",
        "shrink",
        "Cover is over the size limit: Shrink cover can reduce it (optional)",
        None,
    ),
)
#: The undos, whose rows show no change lines and no notes.
_UNDOS: Final = ("undo-art", "undo-tags", "undo-track-tags")
#: The run-record fields the callouts' texts name.
_RECORD_FIELDS: Final = frozenset({"off_square_text"})


def _counts_line(manifest: dk_manifest.Manifest, **counts: int) -> str:
    """A Fix album counts line with *counts* by field name, every other field 0.

    Built from the summary pattern itself, so a field it gains is on the line too.
    """
    pattern = manifest.actions["run"].summary.pattern.pattern
    required = pattern.partition("(?: · undo tags")[0].removeprefix("^")
    # Each count left is on the line, an optional one (`small unfound`) included.
    line = required.replace("(?: ·", " ·")
    for name in manifest.actions["run"].summary.pattern.groupindex:
        line = line.replace(f"(?P<{name}>\\d+)", str(counts.pop(name, 0)))
    line = line.replace(")?", "")
    if counts:
        raise KeyError(f"not on the counts line: {sorted(counts)}")
    return line


class DeclaredTest(unittest.TestCase):
    """The status document the app reads carries every part the manifest opts into."""

    def setUp(self) -> None:
        document = json.loads(dock.MANIFEST.read_text(encoding="utf-8"))
        self.manifest = dk_manifest.parse_manifest(document, dock.MANIFEST.parent)
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        status = dk_status.status_document(self.manifest, Path(scratch.name), 5)
        # Through JSON, as the app gets it.
        self.status: dict[str, Any] = json.loads(json.dumps(status))
        self.actions = {each["name"]: each for each in self.status["actions"]}

    def test_the_cover_shows_on_every_row_and_says_how_square_it_is(self) -> None:
        cover = self.status["cover"]
        for flag in ("row_thumbnail", "show_on_finished", "show_squareness"):
            with self.subTest(flag=flag):
                self.assertIs(cover.get(flag), True)

    def test_each_art_writing_action_names_its_pictures_and_no_other_does(self) -> None:
        captions = {"before_label": "Before", "after_label": "After"}
        applied = {"before": "media.before", "after": "media.after", **captions}
        undone = {
            "before": "undo_media.before",
            "after": "undo_media.after",
            **captions,
        }
        expected = {
            # Fix album never changes the picture, so it alone labels one shown once.
            "run": {**applied, "unchanged_label": "Picture unchanged"},
            **dict.fromkeys(
                (
                    *PICTURE_CHANGES,
                    "choose-cover",
                    "use-track-cover",
                    "choose-cover-center",
                    "choose-cover-split",
                ),
                applied,
            ),
            "undo-art": undone,
        }
        named = {n: a["media"] for n, a in self.actions.items() if "media" in a}
        self.assertEqual(named, expected)
        # A top-level one would stand in for Undo tags, whose record names no picture.
        self.assertNotIn("media", self.status)

    def test_every_guide_but_the_undos_names_the_changes_and_the_notes(self) -> None:
        guides = {
            "changes": self.actions["run"]["tracks"],
            "after.changes": self.status["tracks"],
        }
        for changes, guide in guides.items():
            with self.subTest(changes=changes):
                self.assertEqual(guide.get("changes"), changes)
                self.assertEqual(guide.get("run_notes"), "notes")

    def test_the_undos_guide_is_the_top_level_one_without_changes_or_notes(
        self,
    ) -> None:
        # An undo's record is the run it undid, whose lines say what is now taken back.
        hidden = ("changes", "run_notes")
        shown = {k: v for k, v in self.status["tracks"].items() if k not in hidden}
        for name in _UNDOS:
            with self.subTest(action=name):
                self.assertEqual(self.actions[name]["tracks"], shown)

    def test_only_fix_album_and_the_undos_replace_the_top_level_guide(self) -> None:
        own = [n for n, a in self.actions.items() if a["tracks"] is not None]
        self.assertEqual(own, ["run", *_UNDOS, "undo-identify"])

    def test_fix_albums_callouts_are_the_owners(self) -> None:
        shown = [
            (
                each["field"],
                each["tone"],
                each.get("action"),
                each["text"],
                each.get("fallback_text"),
            )
            for each in self.actions["run"].get("callouts", [])
        ]
        self.assertEqual(shown, list(_CALLOUTS))
        for each in self.actions["run"].get("callouts", []):
            self.assertEqual(each["above"], 0)

    def test_only_run_choose_cover_and_find_cover_have_callouts(self) -> None:
        named = [n for n, a in self.actions.items() if "callouts" in a]
        self.assertEqual(named, ["run", "choose-cover", "find-cover"])


class CalloutTest(unittest.TestCase):
    """Fix album's callouts against its summary: names, counts, buttons and wording."""

    def setUp(self) -> None:
        self.manifest = dk_manifest.load_manifest(dock.MANIFEST)
        self.fix_album = self.manifest.actions["run"]

    def shown(
        self, record: dict[str, Any] | None = None, **counts: int
    ) -> list[tuple[str, str, str | None]]:
        """The callouts of a row whose counts line has *counts*, over *record*."""
        values = dk_manifest.summary_values(
            self.manifest, _counts_line(self.manifest, **counts)
        )
        return callouts_shown(self.manifest, "run", values, record or {})

    def test_every_placeholder_is_a_summary_field_or_a_known_record_field(self) -> None:
        # The kit reads a misspelled count as a record field when a fallback stands by,
        # and would then show the fallback for good; so each name is checked here, and
        # the end-to-end suite finds the record's in a real record.
        self.assertTrue(self.fix_album.callouts)
        summary = dk_manifest_fields.summary_names(self.fix_album.summary)
        recorded = {field.name for field in dataclasses.fields(tf_record.FixRecord)}
        self.assertLessEqual(_RECORD_FIELDS, recorded)
        for callout in self.fix_album.callouts:
            for text in (callout.text, callout.fallback_text or ""):
                named = {
                    field
                    for field, _spec, _conversion in dk_manifest_fields.template_fields(
                        text, callout.field
                    )
                }
                with self.subTest(text=text):
                    self.assertLessEqual(named, summary | _RECORD_FIELDS)

    def test_the_review_callouts_are_exactly_what_the_look_count_adds(self) -> None:
        review = [c.field for c in self.fix_album.callouts if c.tone == "review"]
        self.assertCountEqual(review, self.fix_album.summary.sums["look"])

    def test_each_count_alone_shows_one_callout_and_the_summary_agrees(self) -> None:
        for field, tone, action, text, _fallback in _CALLOUTS:
            with self.subTest(field=field):
                line = _counts_line(self.manifest, **{field: 1})
                values = dk_manifest.summary_values(self.manifest, line)
                self.assertEqual(values["look"], str(int(tone == "review")))
                filled = text.replace("{off_square_text}", "1%").replace(
                    "{errors} {errors:error|errors}", "1 error"
                )
                self.assertEqual(
                    self.shown({"off_square_text": "1%"}, **{field: 1}),
                    [(tone, filled, action)],
                )

    def test_nothing_to_review_shows_no_callout(self) -> None:
        self.assertEqual(self.shown(tags=2, art=3, coverless=1), [])

    def test_the_summary_counts_every_error_the_callout_names(self) -> None:
        line = _counts_line(self.manifest, art=14, errors=2, square=1, shrink=1)
        values = dk_manifest.summary_values(self.manifest, line)
        self.assertEqual(values["look"], "3")
        texts = [text for _tone, text, _action in self.shown(errors=2)]
        self.assertEqual(texts, ["2 errors: see details below"])

    def test_an_older_runs_record_shows_the_fallback(self) -> None:
        for record in ({}, {"off_square_text": None}):
            with self.subTest(record=record):
                self.assertEqual(
                    self.shown(record, square=1),
                    [
                        (
                            "review",
                            "Optional: the cover is off square. Square cover trims it",
                            "square",
                        )
                    ],
                )

    def test_a_history_row_from_before_small_unfound_shows_what_it_counted(
        self,
    ) -> None:
        # The history keeps the values a run was read with, so an older row lacks the key.
        values = dk_manifest.summary_values(
            self.manifest, _counts_line(self.manifest, not_found=1)
        )
        del values["small_unfound"]
        with tempfile.TemporaryDirectory() as scratch:
            state = Path(scratch)
            moment = "2026-12-20T10:00:00Z"
            dk_history.append(
                state,
                dk_history.Record(
                    "00000000000000000001-0123abcd",
                    "/Some Album",
                    0,
                    "older",
                    moment,
                    moment,
                    values=values,
                ),
            )
            status: Any = dk_status.status_document(self.manifest, state, 1)
        (row,) = status["history"]
        self.assertEqual(row["values"], values)
        self.assertEqual(row["values"]["look"], "1")
        self.assertEqual(
            callouts_shown(self.manifest, "run", row["values"], {}),
            [
                (
                    "review",
                    "No cover found: use Choose cover… to pick an image file",
                    None,
                )
            ],
        )

    def test_each_callouts_button_is_offered_and_named_in_its_text(self) -> None:
        captions = {
            picture.action: picture.label for picture in self.fix_album.pictures
        }
        for callout in self.fix_album.callouts:
            if callout.action is None:
                continue
            with self.subTest(field=callout.field):
                values = dk_manifest.summary_values(
                    self.manifest, _counts_line(self.manifest, **{callout.field: 1})
                )
                self.assertIsNone(offer(self.manifest, callout.action, "run", values))
                label = self.manifest.actions[callout.action].label
                self.assertTrue(
                    label in callout.text
                    or captions.get(callout.action, label) in callout.text
                )

    def test_a_small_shared_cover_beside_an_off_square_find_names_one_way_out(
        self,
    ) -> None:
        # A small shared cover comes with find's proposal, whole (`proposed`) or as two
        # crops (`proposed_big`); the crops gray Use this cover, so its line names none.
        counts = {"shared_small": 1, "proposed_big": 1}
        self.assertEqual(
            self.shown({}, **counts),
            [
                (
                    "review",
                    "Found an off-square cover: pick Found, center crop or Found,"
                    " split below",
                    "use-cover-center",
                ),
                (
                    "review",
                    "Shared cover is below minimum size: the found cover can replace it",
                    None,
                ),
            ],
        )
        values = dk_manifest.summary_values(
            self.manifest, _counts_line(self.manifest, **counts)
        )
        self.assertIsNotNone(offer(self.manifest, "use-cover", "run", values))
        self.assertIsNone(offer(self.manifest, "use-cover-center", "run", values))


if __name__ == "__main__":  # pragma: no cover - the suite's direct entry point
    unittest.main()
