"""The cover pictures, changes, notes and review line of real runs, through the queue.

The kit's own queue is drained on one built album, its notifier a fake and its home a
temporary folder. Then every path the manifest declares is read in the record files the
actions wrote, as the app does, and every picture they name is opened.
"""

from __future__ import annotations

import contextlib
import io
import itertools
import json
import os
import sys
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Final
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))

import dock_case  # noqa: E402, F401 - beside this file; puts the kit and tools on sys.path

import dk_drain  # noqa: E402 - on sys.path through dock_case
import dk_spool  # noqa: E402 - on sys.path through dock_case
import dk_status  # noqa: E402 - on sys.path through dock_case
import dk_view_spec  # noqa: E402 - on sys.path through dock_case
from dock_case import (  # noqa: E402 - beside this file
    NEAR_SQUARE,
    TRACKS,
    AlbumCase,
    build_album,
    callouts_shown,
    jpeg,
    recorded_pictures,
    value_at,
)
from mutagen.id3 import ID3, TIT2  # noqa: E402 - a project dependency
from PIL import Image  # noqa: E402 - a project dependency

#: The rules of the end-to-end album: the shared ones, and title case fixed.
_TITLE_RULES: Final = '\n[consistency]\ncapitalization = "fix"\n'
#: Each track's title before and after that fix.
_TITLES: Final = (("quiet morning", "Quiet Morning"), ("second light", "Second Light"))
#: The rows of `QueueTest` whose action is an undo.
_UNDO_ROWS: Final = frozenset({"undo-art", "undo-fix-art", "undo-tags"})


@dataclass(frozen=True)
class _Row:
    """One drained job: its history row and its record, read before the next job ran."""

    action: str
    history: dict[str, Any]
    record: dict[str, Any]
    folder: Path


class QueueTest(AlbumCase):
    """Fix album, Square cover, and every undo, through the kit's own queue."""

    #: Each row's name here, to its action: Undo art takes Square's run, then Fix album's.
    steps: ClassVar[dict[str, str]] = {
        "run": "run",
        "square": "square",
        "undo-art": "undo-art",
        "undo-fix-art": "undo-art",
        "undo-tags": "undo-tags",
    }
    rows: ClassVar[dict[str, _Row]]
    album: ClassVar[Path]
    state: ClassVar[Path]

    @classmethod
    def setUpClass(cls) -> None:
        """Build the album and drain one job of each step, reading each record at once."""
        super().setUpClass()
        with cls.rules.open("a", encoding="utf-8", newline="\n") as rules:
            rules.write(_TITLE_RULES)
        cls.album = cls.root / "Entry Album"
        cls.state = cls.root / "state"
        build_album(cls.album, jpeg(NEAR_SQUARE))
        for name, (title, _fixed) in zip(TRACKS, _TITLES, strict=True):
            tag = ID3(cls.album / name)
            tag.add(TIT2(encoding=3, text=[title]))
            tag.save(cls.album / name, v2_version=4)
        cls.rows = {name: cls.drain(action) for name, action in cls.steps.items()}

    @classmethod
    def drain(cls, action: str) -> _Row:
        """Queue *action* on the album, drain it for real, and read what it recorded."""
        dk_spool.enqueue(cls.state, [cls.album], time.time_ns, action=action)
        seams = dk_drain.Seams(
            run_item=dk_drain.real_run_item,
            notify=lambda _argv: 0,  # never a real notification
            clock_ns=time.time_ns,
            now_iso=dk_drain.utc_now_iso,
        )
        # The drained command inherits this process's environment: the temporary home.
        env = {**cls.env, "PYTHONDONTWRITEBYTECODE": "1"}
        said = io.StringIO()
        with (
            mock.patch.dict(os.environ, env, clear=True),
            contextlib.redirect_stderr(said),
        ):
            ran = dk_drain.drain(cls.manifest, cls.state, sys.executable, seams)
        if ran != 1:
            raise AssertionError(f"{action} was not run: {said.getvalue()}")
        status: Any = dk_status.status_document(cls.manifest, cls.state, 1)
        (history,) = status["history"]
        if history["record"] is None:
            raise AssertionError(f"{action}: {history['summary']}: {said.getvalue()}")
        path = cls.album / history["record"]
        record = json.loads(path.read_text(encoding="utf-8"))
        return _Row(action, history, record, path.parent)

    def callouts(self, name: str) -> list[tuple[str, str, str | None]]:
        """The callouts row *name* shows."""
        row = self.rows[name]
        return callouts_shown(
            self.manifest, row.action, row.history["values"], row.record
        )

    def sizes(self, name: str) -> dict[str, tuple[int, int] | None]:
        """Each side of row *name*'s pictures to its size; None for no cover there."""
        row = self.rows[name]
        pictures = recorded_pictures(self.manifest, row.action, row.record, row.folder)
        sizes: dict[str, tuple[int, int] | None] = {}
        for side, path in pictures.items():
            if path is None:
                sizes[side] = None
                continue
            with Image.open(path) as image:
                sizes[side] = image.size
        return sizes

    def guide(self, name: str) -> dk_view_spec.TracksSpec:
        """The tracks guide row *name* is read through: its action's own, or the shared."""
        guide = self.manifest.actions[self.steps[name]].tracks or self.manifest.tracks
        assert guide is not None  # narrows: the manifest names one
        return guide

    def track_values(self, name: str, path: str) -> dict[str, Any]:
        """Each track of row *name*'s record, by name, to its value at *path*."""
        guide = self.guide(name)
        return {
            value_at(track, guide.name_field): value_at(track, path)
            for track in value_at(self.rows[name].record, guide.list_field)
        }

    def changes(self, name: str) -> dict[str, list[str]]:
        """Each track's change lines at the path row *name*'s tracks guide names."""
        path = self.guide(name).changes
        assert path is not None  # narrows: every row's guide but the undos' names one
        return self.track_values(name, path)

    def notes(self, name: str) -> list[str]:
        """The run notes at the path row *name*'s tracks guide names."""
        path = self.guide(name).run_notes
        assert path is not None  # narrows: every row's guide but the undos' names one
        notes: list[str] = value_at(self.rows[name].record, path)
        return notes

    def test_every_step_exits_0(self) -> None:
        codes = {name: row.history["exit_code"] for name, row in self.rows.items()}
        self.assertEqual(codes, dict.fromkeys(self.steps, 0))

    def test_the_fix_album_row_says_how_many_to_review(self) -> None:
        self.assertEqual(
            self.rows["run"].history["summary"],
            "2 tag changes, folder.jpg added. 1 suggestion",
        )

    def test_the_one_to_review_is_the_callout_naming_square_cover(self) -> None:
        self.assertEqual(
            self.callouts("run"),
            [
                (
                    "review",
                    "Optional: the cover is 1% off square. Square cover trims it",
                    "square",
                )
            ],
        )
        self.assertEqual(self.rows["run"].history["values"]["look"], "1")
        # The one record field a callout names, written under that very name.
        self.assertEqual(self.rows["run"].record["off_square_text"], "1%")

    def test_fix_album_lists_what_it_changed_in_each_track(self) -> None:
        # The artist, which no built track carries, is filled in by the same rules.
        artist = 'Artist: "" → "Example Band"'
        self.assertEqual(
            self.changes("run"),
            {
                name: ["Removed Encoded by", f'Title: "{before}" → "{after}"', artist]
                for name, (before, after) in zip(TRACKS, _TITLES, strict=True)
            },
        )

    def test_fix_album_notes_the_sidecar_no_track_shows(self) -> None:
        self.assertEqual(self.notes("run"), ["Created folder.jpg"])

    def test_square_cover_lists_the_replaced_cover_and_no_note(self) -> None:
        self.assertEqual(
            self.changes("square"), dict.fromkeys(TRACKS, ["cover replaced"])
        )
        self.assertEqual(self.notes("square"), [])

    def test_an_undo_row_shows_each_track_but_no_change_line_and_no_note(self) -> None:
        for name in _UNDO_ROWS:
            with self.subTest(row=name):
                guide = self.guide(name)
                self.assertIsNone(guide.changes)
                self.assertIsNone(guide.run_notes)
                outcomes = self.track_values(name, guide.outcome_field)
                self.assertEqual(set(outcomes), set(TRACKS))
                self.assertLessEqual(set(outcomes.values()), set(guide.outcomes))
        # The records do hold lines of the undone runs, which the window must not show.
        self.assertEqual(
            self.rows["undo-fix-art"].record["notes"], ["Created folder.jpg"]
        )
        for name in ("undo-art", "undo-tags"):
            with self.subTest(row=name):
                self.assertTrue(all(self.track_values(name, "after.changes").values()))

    def test_an_applying_rows_changes_and_notes_are_lists_of_text(self) -> None:
        for name in self.steps.keys() - _UNDO_ROWS:
            with self.subTest(row=name):
                lines = [
                    *self.notes(name),
                    *itertools.chain.from_iterable(self.changes(name).values()),
                ]
                self.assertTrue(lines)
                for line in lines:
                    self.assertIsInstance(line, str)

    def test_fix_albums_pictures_are_the_cover_it_left_as_it_was(self) -> None:
        self.assertEqual(
            self.sizes("run"), {"before": NEAR_SQUARE, "after": NEAR_SQUARE}
        )

    def test_square_covers_pictures_go_from_off_square_to_square(self) -> None:
        sizes = self.sizes("square")
        self.assertEqual(sizes["before"], NEAR_SQUARE)
        after = sizes["after"]
        assert after is not None  # narrows: the run left a cover
        self.assertEqual(after[0], after[1])

    def test_undo_arts_pictures_go_back_the_other_way(self) -> None:
        squared = self.sizes("square")
        self.assertEqual(
            self.sizes("undo-art"),
            {"before": squared["after"], "after": squared["before"]},
        )

    def test_undo_art_names_its_own_pair_not_the_undone_runs(self) -> None:
        # One manifest holds both pairs, so a wrong path would show the run's again.
        record = self.rows["undo-art"].record
        self.assertNotEqual(record["media"], record["undo_media"])
        self.assertNotIn("undo_media", self.rows["square"].record)

    def test_undo_tags_records_no_picture(self) -> None:
        self.assertIsNone(self.manifest.actions["undo-tags"].media)
        self.assertNotIn("media", self.rows["undo-tags"].record)


if __name__ == "__main__":  # pragma: no cover - the suite's direct entry point
    unittest.main()
