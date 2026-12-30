"""Entry 7 manifest contract and end-to-end album tests for ``tagsmith.dock.json``."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import dock_case  # noqa: E402, F401 - puts dock, dock_kit, and tools on sys.path
import dk_actions  # noqa: E402 - on sys.path through dock_case
import dk_argv  # noqa: E402 - on sys.path through dock_case
import dk_manifest  # noqa: E402 - on sys.path through dock_case
import dk_status  # noqa: E402 - on sys.path through dock_case
import dock  # noqa: E402 - on sys.path through dock_case
from bounded_run import run_bounded  # noqa: E402 - on sys.path through dock_case
from dock_case import (  # noqa: E402 - in tests/
    FAR_FROM_SQUARE,
    AlbumCase,
    build_album,
    callouts_shown,
    jpeg,
    offer,
)


class Entry7ManifestTest(unittest.TestCase):
    """Verify Entry 7 manifest declarations load through ``dock_kit`` and match contracts."""

    def setUp(self) -> None:
        self.manifest = dk_manifest.load_manifest(dock.MANIFEST)

    def test_library_toolbar_menu_grouping_and_edit_rules_standalone(self) -> None:
        sweep = self.manifest.actions["sweep"]
        self.assertEqual(sweep.label, "Sweep tags")
        self.assertEqual(sweep.group, "Library")
        self.assertEqual(sweep.group_symbol, "books.vertical")
        for key, label in (
            ("art-sweep", "Sweep art"),
            ("art-sweep-find", "Find missing covers"),
            ("clear-library-backups", "Clear library backups"),
        ):
            action = self.manifest.actions[key]
            self.assertEqual(action.scope, dk_actions.ActionScope.GLOBAL)
            self.assertEqual(action.label, label)
            self.assertEqual(action.group, "Library")
            self.assertIsNotNone(action.confirm)
        self.assertIsNone(self.manifest.actions["edit-rules"].group)

    def test_choose_cover_pick_file_pictures_callout_and_crops(self) -> None:
        choose = self.manifest.actions["choose-cover"]
        self.assertEqual(choose.label, "Choose cover…")
        assert choose.pick_file is not None
        self.assertEqual(choose.pick_file.extensions, ("jpg", "jpeg", "png"))
        self.assertIn("{file}", choose.command)
        assert choose.confirm is not None
        self.assertIn("{file_name}", choose.confirm)
        self.assertIn("{item_name}", choose.confirm)
        self.assertIsNone(choose.offer_when)
        self.assertEqual(
            [p.action for p in choose.pictures],
            ["choose-cover-center", "choose-cover-split"],
        )
        values = dk_manifest.summary_values(
            self.manifest,
            "changed 0 · unchanged 0 · errors 0 · undo tags 0 · undo art 1 · previews 1",
            action="choose-cover",
        )
        self.assertEqual((values["previews"], values["look"]), ("1", "1"))
        self.assertIsNone(
            offer(self.manifest, "choose-cover-center", "choose-cover", values)
        )
        self.assertIsNone(
            offer(self.manifest, "choose-cover-split", "choose-cover", values)
        )
        shown = callouts_shown(self.manifest, "choose-cover", values, {})
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0][0], "review")

    def test_find_cover_tracks_and_undos(self) -> None:
        find_act = self.manifest.actions["find-cover"]
        self.assertEqual(find_act.label, "Search for cover")
        self.assertIsNone(find_act.confirm)
        self.assertEqual(
            [p.action for p in find_act.pictures],
            ["use-cover", "use-cover-center", "use-cover-split"],
        )
        for name in ("use-cover", "use-cover-center", "use-cover-split"):
            self.assertEqual(
                self.manifest.actions[name].offered_on, ("run", "find-cover")
            )
        tracks = self.manifest.actions["run"].tracks
        assert tracks is not None
        self.assertEqual(tracks.run_errors, "step_errors")
        self.assertEqual(len(tracks.reasons), 1)
        self.assertEqual(
            (tracks.reasons[0].path, tracks.reasons[0].text), ("", "{error}")
        )

    def test_offer_without_record_set_on_expected_actions(self) -> None:
        expected = {
            "choose-cover",
            "choose-cover-center",
            "choose-cover-split",
            "scan-album",
            "find-cover",
            "use-track-cover",
            "undo-track-tags",
            "clear-backups",
            "prune-backups",
            "health-scan-album",
            "health-gain-album",
            "health-undo-gain-album",
            "health-undo-genres-album",
            "health-genres-album",
            "identify-album",
            "review-identify",
            "undo-identify",
            "use-cover",
            "use-cover-center",
            "use-cover-split",
            "undo-art",
            "undo-tags",
        }
        actual = {
            name
            for name, action in self.manifest.actions.items()
            if action.offer_without_record
        }
        self.assertEqual(actual, expected)
        with tempfile.TemporaryDirectory() as tmp:
            status = dk_status.status_document(self.manifest, Path(tmp), 5)
        raw_actions = status["actions"]
        assert isinstance(raw_actions, list)
        status_offered = {
            entry["name"]
            for entry in raw_actions
            if entry.get("offer_without_record") is True
        }
        self.assertEqual(status_offered, expected)


class Entry7RealAlbumTest(AlbumCase):
    """End-to-end tests running choose-cover, crop preview, prune, and clear on real albums."""

    def test_choose_cover_wide_image_writes_previews_then_center_crop_applies(
        self,
    ) -> None:
        album = self.root / "Choose Wide Album"
        build_album(album)
        wide = self.root / "wide-cover.jpg"
        wide.write_bytes(jpeg(FAR_FROM_SQUARE))

        argv = dk_argv.action_argv(
            self.manifest.actions["choose-cover"],
            self.manifest.tool_dir,
            album,
            {"": sys.executable},
            file=wide,
        )
        done = run_bounded(
            [argv[0], "-I", "-B", *argv[1:]],
            timeout=dock_case.RUN_TIMEOUT_SECONDS,
            env=self.env,
            cwd=self.root,
        )
        self.assertEqual(done.returncode, 2, done.stderr)
        values = dk_manifest.summary_values(
            self.manifest, done.stdout, action="choose-cover"
        )
        self.assertEqual(values["previews"], "1", done.stdout)
        self.assertTrue(
            (album / ".tagsmith-art/.previews/proposal-center.jpg").is_file()
        )
        self.assertTrue(
            (album / ".tagsmith-art/.previews/proposal-split.jpg").is_file()
        )

        applied = self.run_action("choose-cover-center", album)
        self.assertEqual(applied.code, 0, applied.stdout)
        self.assertEqual(applied.summary, "2 changed, 0 errors")
        self.assertEqual(applied.values["undo_art"], "1")

    def test_prune_and_clear_backups_on_real_album(self) -> None:
        album = self.root / "Backup Album"
        build_album(album, jpeg((150, 150)))
        fixed = self.run_action("run", album)
        self.assertEqual(fixed.code, 0, fixed.stdout)

        pruned = self.run_action("prune-backups", album)
        self.assertEqual(pruned.code, 0, pruned.stdout)
        self.assertEqual(pruned.values["errors"], "0")

        cleared = self.run_action("clear-backups", album)
        self.assertEqual(cleared.code, 0, cleared.stdout)
        self.assertEqual(cleared.values["cleared"], "2")
        self.assertEqual(cleared.values["undo_tags"], "0")
        self.assertEqual(cleared.values["undo_art"], "0")
        self.assertFalse((album / ".tagsmith").exists())
        self.assertFalse((album / ".tagsmith-art").exists())


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
