"""The dock entry file: its manifest, both tracks guides, and a real run of the file.

Nothing here installs a Quick Action or the Dock app, or touches the real home folder:
each run of the entry file points ``HOME`` at a temporary folder. The suite under
`tests/`, which `load_tests` below folds in, runs the manifest's commands for real and
walks the full undo stack.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Final

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE / "tests"))

import dock_case  # noqa: E402, F401 - in tests/; puts the kit and the tools on sys.path

_PROJECT = _HERE.parent

import dock  # noqa: E402 - on sys.path through dock_case
import dk_actions  # noqa: E402 - on sys.path through dock_case
import dk_argv  # noqa: E402 - on sys.path through dock_case
import dk_manifest  # noqa: E402 - on sys.path through dock_case
import dk_stream  # noqa: E402 - on sys.path through dock_case
import tagsmith_project  # noqa: E402 - on sys.path through dock_case
import tf_record  # noqa: E402 - on sys.path through dock_case
import ts_records  # noqa: E402 - on sys.path through dock_case
from bounded_run import run_bounded  # noqa: E402 - on sys.path through dock_case
from dock_case import (  # noqa: E402 - in tests/, inserted above
    ACTIONS,
    APP_LIBRARIES,
    COVER_FILES,
    GLOBAL_ACTIONS,
    NO_COVER,
    NOTHING_IN_ART,
    PICTURE_CHANGES,
    RUN_TIMEOUT_SECONDS,
    offer,
)

#: Each art action's options after `art --mode apply --album <the folder>`.
_ART_OPTIONS: Final = {
    "shrink": ["--shrink"],
    "square": ["--square"],
    "use-shared-cover": ["--cover", "common"],
    "use-cover": ["--cover", "candidate"],
    "use-cover-center": ["--cover", "candidate", "--crop", "center"],
    "use-cover-split": ["--cover", "candidate", "--crop", "split"],
    "square-center": ["--square", "--crop", "center"],
    "square-split": ["--square", "--crop", "split"],
}
#: Fix album's counts line fields, in its order, each with its label on the line.
_COUNTS: Final = (
    ("tags", "tags changed"),
    ("art", "art changed"),
    ("errors", "errors"),
    ("shrink", "shrink"),
    ("square", "square"),
    ("square_big", "square big"),
    ("proposed", "proposed"),
    ("proposed_big", "proposed big"),
    ("not_found", "no cover found"),
    ("shared", "shared"),
    ("shared_small", "shared small"),
    ("shared_small_unfound", "shared small unfound"),
    ("coverless", "coverless"),
    ("small_unfound", "small unfound"),
)
#: Use shared cover's hover reasons.
_SAME_COVER: Final = "Every track has the same cover"
_SMALL_FOUND: Final = "The shared cover is too small; use the found one"
_SMALL_UNFOUND: Final = "The shared cover is too small, and none was found"


def _counts_line(
    counts: Mapping[str, int], undo: tuple[int, int] | None = (0, 0)
) -> str:
    """Fix album's counts line with *counts* by field, the rest 0, and the *undo* state."""
    line = " · ".join(f"{label} {counts.get(field, 0)}" for field, label in _COUNTS)
    if undo is None:
        return line
    return f"{line} · undo tags {undo[0]} · undo art {undo[1]}"


class ManifestTest(unittest.TestCase):
    """The manifest beside the entry file loads and names tagsmith's actions."""

    def setUp(self) -> None:
        self.manifest = dk_manifest.load_manifest(dock.MANIFEST)

    def test_the_manifest_is_the_one_beside_the_entry_file(self) -> None:
        self.assertEqual(dock.MANIFEST, _HERE / "tagsmith.dock.json")
        self.assertEqual(self.manifest.name, "tagsmith")
        self.assertEqual(self.manifest.action_title, "Tagsmith: Fix album")
        self.assertEqual(self.manifest.tool_dir, _HERE)

    def test_it_takes_folders_only(self) -> None:
        self.assertTrue(self.manifest.accepts.folders)
        self.assertEqual(self.manifest.accepts.extensions, ())

    def test_the_actions_come_in_button_order(self) -> None:
        self.assertEqual(tuple(self.manifest.actions), (*ACTIONS, *GLOBAL_ACTIONS))

    def test_a_drop_runs_fix_on_the_folder_via_dispatch(self) -> None:
        album = Path("/Music/Some Artist/Some Album")
        self.assertEqual(
            dk_manifest.item_argv(self.manifest, album, "python-x"),
            [
                "python-x",
                str(_HERE / "dock.py"),
                "--dispatch",
                "run",
                "--item",
                str(album),
            ],
        )

    def test_each_art_action_dispatches_its_own_mode(self) -> None:
        album = Path("/Music/Some Artist/Some Album")
        for name in _ART_OPTIONS:
            with self.subTest(action=name):
                self.assertEqual(
                    dk_argv.action_argv(
                        self.manifest.actions[name],
                        self.manifest.tool_dir,
                        album,
                        {"": "python-x"},
                    ),
                    [
                        "python-x",
                        str(_HERE / "dock.py"),
                        "--dispatch",
                        name,
                        "--item",
                        str(album),
                    ],
                )

    def test_every_item_command_dispatches_through_dock_py(self) -> None:
        for name in ACTIONS:
            action = self.manifest.actions[name]
            expected = (
                (
                    "{python}",
                    "./dock.py",
                    "--dispatch",
                    name,
                    "--item",
                    "{item}",
                    "--file",
                    "{file}",
                    "{settings}",
                )
                if name in ("choose-cover", "use-track-cover", "undo-track-tags")
                else (
                    "{python}",
                    "./dock.py",
                    "--dispatch",
                    name,
                    "--item",
                    "{item}",
                    "{settings}",
                )
            )
            with self.subTest(action=action.name):
                self.assertEqual(action.command, expected)

    def test_both_undos_dispatch_their_pending_modes(self) -> None:
        for name in ("undo-art", "undo-tags"):
            with self.subTest(action=name):
                self.assertEqual(
                    self.manifest.actions[name].command[2:4], ("--dispatch", name)
                )

    def test_every_action_is_stopped_as_a_ctrl_c(self) -> None:
        for action in self.manifest.actions.values():
            with self.subTest(action=action.name):
                self.assertEqual(action.stop.signal, dk_actions.StopSignal.SIGINT)

    def test_read_only_and_editor_actions_run_without_asking(self) -> None:
        no_confirm = {
            "run",
            "scan-album",
            "find-cover",
            "health-scan-album",
            "identify-album",
            "review-identify",
            "scan-library-tags",
            "scan-library-art",
            "health-scan-library",
            "identify-scan-library",
            "review-identify-library",
            "edit-rules",
        }
        for action in self.manifest.actions.values():
            with self.subTest(action=action.name):
                if action.name in no_confirm:
                    self.assertIsNone(action.confirm)
                elif action.scope == dk_actions.ActionScope.GLOBAL:
                    self.assertIsNotNone(action.confirm)
                else:
                    assert action.confirm is not None  # narrows: each names one
                    self.assertIn("{item_name}", action.confirm)

    def test_the_undos_are_offered_on_every_row(self) -> None:
        for name in ("undo-art", "undo-tags"):
            with self.subTest(action=name):
                offered = self.manifest.actions[name].offered_on
                self.assertEqual(offered, ACTIONS)

    def test_the_picture_changes_are_offered_on_their_declaring_rows(self) -> None:
        for name in PICTURE_CHANGES:
            expected = (
                ("run", "find-cover")
                if name in ("use-cover", "use-cover-center", "use-cover-split")
                else ("run",)
            )
            with self.subTest(action=name):
                self.assertEqual(self.manifest.actions[name].offered_on, expected)

    def test_fix_album_pictures_each_picture_change_but_the_fixed_rows(self) -> None:
        # Shrink, Square and Use shared cover sit in the fixed row, with no picture.
        pictures = self.manifest.actions["run"].pictures
        self.assertEqual(
            [picture.action for picture in pictures], list(PICTURE_CHANGES[3:])
        )
        for picture in pictures:
            with self.subTest(picture=picture.label):
                jpg, png = picture.files
                self.assertTrue(jpg.startswith(".tagsmith-art/"))
                self.assertEqual(Path(jpg).with_suffix(".png"), Path(png))

    def test_a_missing_undo_state_reads_as_nothing_to_undo(self) -> None:
        values = dk_manifest.summary_values(
            self.manifest, _counts_line({"tags": 1}, undo=None)
        )
        self.assertEqual((values["undo_tags"], values["undo_art"]), ("0", "0"))
        self.assertEqual(
            offer(self.manifest, "undo-art", "run", values), NOTHING_IN_ART
        )

    def test_the_row_reads_the_result_fix_album_words(self) -> None:
        line = _counts_line({"tags": 1, "shared": 1}, undo=(0, 1))
        self.assertEqual(
            dk_manifest.render_summary(
                self.manifest, f"{line} · result 1 tag change. 1 to review", 0
            ),
            "1 tag change. 1 to review",
        )
        self.assertEqual(dk_manifest.render_summary(self.manifest, line, 0), "Finished")

    def test_a_stage_is_shown_as_it_reads_and_draws_no_count(self) -> None:
        for name in ("run", *PICTURE_CHANGES):
            spec = self.manifest.actions[name].progress
            assert spec is not None  # narrows: each declares one
            for stage in ("Checking the cover", "Preparing the cover"):
                with self.subTest(action=name, stage=stage):
                    reading = dk_stream.read_progress(spec, stage)
                    assert reading is not None  # narrows: the line is progress
                    self.assertEqual(reading.text, stage)
                    self.assertEqual(reading.values["done"], "")
        spec = self.manifest.actions["run"].progress
        assert spec is not None  # narrows: as above
        self.assertEqual(
            dk_stream.progress_text(spec, "Finding a cover"), "Finding a cover"
        )

    def test_a_counts_line_from_before_small_unfound_reads_it_as_0(self) -> None:
        line = _counts_line({"tags": 1, "not_found": 1}, undo=(1, 0))
        older = line.replace(" · small unfound 0", "")
        self.assertNotEqual(older, line)
        values = dk_manifest.summary_values(self.manifest, older)
        self.assertEqual(values, dk_manifest.summary_values(self.manifest, line))
        self.assertEqual((values["small_unfound"], values["look"]), ("0", "1"))

    def test_a_counts_line_without_the_shared_fields_is_not_read(self) -> None:
        # The four shared-cover fields are required: a line lacking them is no summary.
        line = " · ".join(f"{label} 0" for _field, label in _COUNTS[:9])
        self.assertEqual(dk_manifest.summary_values(self.manifest, line), {})


class SharedCoverTest(unittest.TestCase):
    """Use shared cover: its command, its offer and hover reasons, and the look count."""

    def setUp(self) -> None:
        self.manifest = dk_manifest.load_manifest(dock.MANIFEST)
        self.action = self.manifest.actions["use-shared-cover"]

    def reason(self, **counts: int) -> str | None:
        """Use shared cover's offer on a Fix album row whose counts line has *counts*."""
        values = dk_manifest.summary_values(self.manifest, _counts_line(counts))
        return offer(self.manifest, "use-shared-cover", "run", values)

    def look(self, **counts: int) -> str:
        """The look count a Fix album row with *counts* reads."""
        values = dk_manifest.summary_values(self.manifest, _counts_line(counts))
        return values["look"]

    def test_it_is_labeled_and_confirmed_in_the_owners_words(self) -> None:
        self.assertEqual(self.action.label, "Use shared cover")
        self.assertEqual(
            self.action.confirm,
            "Put the cover most tracks share on every track of {item_name}? Tracks"
            " without it get it, and folder.jpg too; Undo art reverses it.",
        )

    def test_it_reads_the_art_apply_summary(self) -> None:
        line = "changed 2 · unchanged 0 · errors 0 · undo tags 0 · undo art 1"
        self.assertEqual(
            dk_manifest.render_summary(
                self.manifest, line, 0, action="use-shared-cover"
            ),
            "2 changed, 0 errors",
        )

    def test_it_is_offered_when_a_shared_cover_can_be_used(self) -> None:
        self.assertIsNone(self.reason(shared=1))

    def test_each_cause_grays_it_with_its_own_reason(self) -> None:
        cases: tuple[tuple[dict[str, int], str], ...] = (
            ({"shared_small_unfound": 1}, _SMALL_UNFOUND),
            ({"shared_small": 1, "proposed": 1}, _SMALL_FOUND),
            ({"coverless": 1, "not_found": 1}, NO_COVER),
            ({}, _SAME_COVER),
        )
        for counts, expected in cases:
            with self.subTest(counts=counts):
                self.assertEqual(self.reason(**counts), expected)

    def test_the_causes_are_read_in_order(self) -> None:
        self.assertEqual(
            self.reason(shared_small_unfound=1, shared_small=1, coverless=1),
            _SMALL_UNFOUND,
        )
        self.assertEqual(self.reason(shared_small=1, coverless=1), _SMALL_FOUND)

    def test_each_shared_finding_counts_as_one_to_review(self) -> None:
        for field in ("shared", "shared_small", "shared_small_unfound"):
            with self.subTest(field=field):
                self.assertEqual(self.look(**{field: 1}), "1")

    def test_a_coverless_album_counts_once_through_no_cover_found(self) -> None:
        self.assertEqual(self.look(coverless=1, not_found=1), "1")

    def test_an_oversized_cover_alone_needs_no_review_and_offers_shrink(self) -> None:
        line = _counts_line({"shrink": 1})
        values = dk_manifest.summary_values(self.manifest, line)
        self.assertEqual(values["look"], "0")
        self.assertIsNone(offer(self.manifest, "shrink", "run", values))


class WindowTest(unittest.TestCase):
    """The app section and the tracks guides, against what the records hold."""

    def setUp(self) -> None:
        self.manifest = dk_manifest.load_manifest(dock.MANIFEST)

    def test_the_app_is_tagsmith_with_its_three_drawings(self) -> None:
        app = self.manifest.app
        assert app is not None  # narrows: the manifest names one
        self.assertEqual(app.display_name, "Tagsmith")
        icons = _HERE / "icon"
        self.assertEqual(app.icon, icons / "app-icon.svg")
        self.assertEqual(app.small_icon, icons / "app-icon-small.svg")
        self.assertEqual(app.menu_icon, icons / "menu-icon.svg")
        self.assertIn(self.manifest.action_title, app.help_line)

    def test_the_cover_names_the_sidecar_first_then_the_embedded_picture(self) -> None:
        app = self.manifest.app
        assert app is not None and app.cover is not None  # narrows: both named
        self.assertEqual(app.cover.files, COVER_FILES)
        self.assertTrue(app.cover.embedded)

    def test_every_outcome_a_run_records_has_a_tone(self) -> None:
        tracks = self.manifest.tracks
        assert tracks is not None  # narrows: the manifest names one
        expected = {status.value for status in ts_records.OutcomeStatus}
        self.assertEqual(set(tracks.outcomes), expected)

    def test_the_apply_rows_track_table_has_no_details_columns(self) -> None:
        # A Restored column must not read "false" on every apply.
        tracks = self.manifest.tracks
        assert tracks is not None  # narrows: the manifest names one
        self.assertEqual(tracks.detail_fields, ())

    def test_the_reason_reads_the_error_the_record_keeps(self) -> None:
        tracks = self.manifest.tracks
        assert tracks is not None  # narrows: the manifest names one
        (reason,) = tracks.reasons
        failed = ts_records.TrackOutcome(
            status=ts_records.OutcomeStatus.ERROR, error="disk full"
        )
        self.assertEqual(reason.text.format_map(vars(failed)), "disk full")
        self.assertEqual(reason.path, "after")

    def test_fix_albums_own_guide_tones_every_verdict(self) -> None:
        tracks = self.manifest.actions["run"].tracks
        assert tracks is not None  # narrows: the action names one
        self.assertEqual(
            set(tracks.outcomes),
            {tf_record.NOT_REACHED, "unchanged", "changed", "error"},
        )
        self.assertEqual(tracks.schema_value, tf_record.SCHEMA)


class SharedLibrariesTest(unittest.TestCase):
    """The project's manifest names the kit and the libraries its app install reaches."""

    def test_the_kit_and_its_app_install_libraries_are_shared_libraries(self) -> None:
        names = {folder.name for folder in tagsmith_project.shared_library_folders()}
        self.assertLessEqual({"dock_kit", "atomic_write", *APP_LIBRARIES}, names)

    def test_the_dock_folder_and_the_app_libraries_are_type_checked(self) -> None:
        dirs = dock_case.type_check_dirs(_PROJECT, _HERE)
        self.assertIn(_HERE.resolve(), dirs)
        named = {entry.name for entry in dirs}
        self.assertLessEqual(set(APP_LIBRARIES) - {"swift_gate"}, named)


class EntryFileTest(unittest.TestCase):
    """The entry file run as a script, in a fresh interpreter, under a temporary home."""

    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name).resolve()
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def run_python(self, *argv: str) -> tuple[int, str, str]:
        """Run the interpreter isolated with *argv*; (exit code, stdout, stderr)."""
        done = run_bounded(
            [sys.executable, "-I", *argv],
            timeout=RUN_TIMEOUT_SECONDS,
            env=self.env,
            cwd=self.home,
        )
        return done.returncode, done.stdout, done.stderr

    def test_help_finds_every_library(self) -> None:
        code, out, err = self.run_python(str(_HERE / "dock.py"), "--help")
        self.assertEqual(code, 0, err)
        self.assertIn("--mode", out)

    def test_the_app_install_modes_find_every_library_they_import(self) -> None:
        # Imported only, never run: install-app would build, sign and install the app.
        probe = (
            f"import sys; sys.path.insert(0, {str(_HERE)!r}); import dock, dock_kit;"
            " import dk_app_install, signed_app, launchd_agent, inkscape_locate;"
            " import swgate_signing; print('imported')"
        )
        code, out, err = self.run_python("-c", probe)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "imported")

    def test_the_status_document_carries_the_pictures_and_the_cover(self) -> None:
        code, out, err = self.run_python(
            str(_HERE / "dock.py"), "--mode", "status", "--format", "json"
        )
        self.assertEqual(code, 0, err)
        document = json.loads(out)
        self.assertEqual(document["cover"]["files"], list(COVER_FILES))
        self.assertFalse((self.home / "Library" / "Services").exists())


def load_tests(
    loader: unittest.TestLoader, standard: unittest.TestSuite, _pattern: str | None
) -> unittest.TestSuite:
    """Return this module's own tests plus every module under `tests/`.

    `check_all` prunes `tests/` by name and discovers the dock's tests through this file.
    """
    suite_dir = _HERE / "tests"
    standard.addTests(
        loader.discover(
            str(suite_dir), pattern="test_*.py", top_level_dir=str(suite_dir)
        )
    )
    return standard


if __name__ == "__main__":  # pragma: no cover - the suite's direct entry point
    unittest.main()
