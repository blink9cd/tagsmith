"""Entry 8 manifest contract and end-to-end album tests for ``tagsmith.dock.json``.

Covers the ``More`` item menu, ``Library`` scan and restart actions, ``Cover sources``
``toml_switches``, and real-album end-to-end runs of ``scan-album``,
``use-track-cover``, and ``undo-track-tags``.
"""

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
import dk_app_layout  # noqa: E402 - on sys.path through dock_case
import dk_argv  # noqa: E402 - on sys.path through dock_case
import dk_manifest  # noqa: E402 - on sys.path through dock_case
import dk_status  # noqa: E402 - on sys.path through dock_case
import dock  # noqa: E402 - on sys.path through dock_case
from bounded_run import run_bounded  # noqa: E402 - on sys.path through dock_case
from dock_case import (  # noqa: E402 - in tests/
    ACTIONS,
    AlbumCase,
    build_album,
    jpeg,
    offer,
)


class Entry8ManifestTest(unittest.TestCase):
    """Verify Entry 8 manifest declarations, More/Library menus, and toml_switches."""

    def setUp(self) -> None:
        self.manifest = dk_manifest.load_manifest(dock.MANIFEST)

    def test_album_menus_cover_undo_and_more_subgroups(self) -> None:
        cover_actions = (
            "choose-cover",
            "shrink",
            "square",
            "use-shared-cover",
            "use-track-cover",
            "find-cover",
        )
        undo_actions = (
            "undo-art",
            "undo-tags",
            "undo-track-tags",
            "health-undo-gain-album",
            "undo-identify",
        )
        more_subgroups = {
            "scan-album": "Inspect",
            "health-scan-album": "Inspect",
            "identify-album": "Identify",
            "review-identify": "Identify",
            "health-gain-album": "Health",
            "health-genres-album": "Health",
            "prune-backups": "Backups",
            "clear-backups": "Backups",
        }
        pictured_actions = (
            "use-cover",
            "use-cover-center",
            "use-cover-split",
            "choose-cover-center",
            "choose-cover-split",
            "square-center",
            "square-split",
        )

        self.assertEqual(self.manifest.actions["choose-cover"].group_symbol, "photo")
        self.assertEqual(
            self.manifest.actions["undo-art"].group_symbol, "arrow.uturn.backward"
        )
        self.assertEqual(
            self.manifest.actions["scan-album"].group_symbol, "ellipsis.circle"
        )

        for name in cover_actions:
            with self.subTest(action=name):
                action = self.manifest.actions[name]
                self.assertEqual(action.scope, dk_actions.ActionScope.ITEM)
                self.assertEqual(action.group, "Cover")
                self.assertIsNone(action.subgroup)

        for name in undo_actions:
            with self.subTest(action=name):
                action = self.manifest.actions[name]
                self.assertEqual(action.scope, dk_actions.ActionScope.ITEM)
                self.assertEqual(action.group, "Undo")
                self.assertIsNone(action.subgroup)
                self.assertTrue(action.offer_without_record)
                self.assertEqual(action.offered_on, ACTIONS)

        for name, subgroup in more_subgroups.items():
            with self.subTest(action=name):
                action = self.manifest.actions[name]
                self.assertEqual(action.scope, dk_actions.ActionScope.ITEM)
                self.assertEqual(action.group, "More")
                self.assertEqual(action.subgroup, subgroup)
                self.assertTrue(action.offer_without_record)
                self.assertEqual(action.offered_on, ACTIONS)

        for name in pictured_actions:
            with self.subTest(action=name):
                action = self.manifest.actions[name]
                self.assertEqual(action.scope, dk_actions.ActionScope.ITEM)
                self.assertIsNone(action.group)
                self.assertIsNone(action.subgroup)

    def test_library_menu_subgroups_and_status_document_fields(self) -> None:
        library_subgroups = {
            "sweep": "Sweep",
            "art-sweep": "Sweep",
            "art-sweep-find": "Sweep",
            "restart-sweep": "Sweep",
            "restart-art-sweep": "Sweep",
            "scan-library-tags": "Scan",
            "scan-library-art": "Scan",
            "identify-scan-library": "Identify",
            "identify-find-library": "Identify",
            "review-identify-library": "Identify",
            "identify-auto-apply": "Identify",
            "identify-restart-sweep": "Identify",
            "health-scan-library": "Health",
            "health-gain-library": "Health",
            "health-genres-library": "Health",
            "clear-library-backups": "Backups",
        }
        for name, subgroup in library_subgroups.items():
            with self.subTest(action=name):
                action = self.manifest.actions[name]
                self.assertEqual(action.scope, dk_actions.ActionScope.GLOBAL)
                self.assertEqual(action.group, "Library")
                self.assertEqual(action.subgroup, subgroup)

        with tempfile.TemporaryDirectory() as tmp:
            doc = dk_status.status_document(self.manifest, Path(tmp), 5)
        raw_actions = doc["actions"]
        assert isinstance(raw_actions, list)
        by_name = {entry["name"]: entry for entry in raw_actions}

        self.assertEqual(by_name["choose-cover"]["group"], "Cover")
        self.assertEqual(by_name["choose-cover"]["group_symbol"], "photo")
        self.assertNotIn("subgroup", by_name["choose-cover"])

        self.assertEqual(by_name["undo-art"]["group"], "Undo")
        self.assertEqual(by_name["undo-art"]["group_symbol"], "arrow.uturn.backward")
        self.assertNotIn("subgroup", by_name["undo-art"])

        self.assertEqual(by_name["scan-album"]["group"], "More")
        self.assertEqual(by_name["scan-album"]["group_symbol"], "ellipsis.circle")
        self.assertEqual(by_name["scan-album"]["subgroup"], "Inspect")
        self.assertEqual(by_name["identify-album"]["subgroup"], "Identify")
        self.assertEqual(by_name["health-gain-album"]["subgroup"], "Health")
        self.assertEqual(by_name["clear-backups"]["subgroup"], "Backups")

        self.assertNotIn("group", by_name["use-cover"])
        self.assertNotIn("subgroup", by_name["use-cover"])

        self.assertEqual(by_name["sweep"]["group"], "Library")
        self.assertEqual(by_name["sweep"]["group_symbol"], "books.vertical")
        self.assertEqual(by_name["sweep"]["subgroup"], "Sweep")
        self.assertEqual(by_name["clear-library-backups"]["subgroup"], "Backups")

    def test_track_pick_file_actions_set_in_item_and_confirm(self) -> None:
        for name in ("use-track-cover", "undo-track-tags"):
            with self.subTest(action=name):
                action = self.manifest.actions[name]
                assert action.pick_file is not None
                self.assertEqual(action.pick_file.extensions, ("mp3",))
                self.assertTrue(action.pick_file.in_item)
                self.assertIn("--file", action.command)
                self.assertIn("{file}", action.command)
                assert action.confirm is not None
                self.assertIn("{file_name}", action.confirm)
                self.assertIn("{item_name}", action.confirm)
        use_cover = self.manifest.actions["use-track-cover"]
        assert use_cover.confirm is not None
        self.assertIn("Undo art", use_cover.confirm)

        self.assertIsNone(
            offer(
                self.manifest,
                "undo-track-tags",
                "run",
                {"undo_tags": "1", "undo_art": "0"},
            )
        )
        self.assertEqual(
            offer(
                self.manifest,
                "undo-track-tags",
                "run",
                {"undo_tags": "0", "undo_art": "1"},
            ),
            "Undo art first",
        )
        self.assertEqual(
            offer(
                self.manifest,
                "undo-track-tags",
                "run",
                {"undo_tags": "0", "undo_art": "0"},
            ),
            "Nothing to undo in the tags",
        )

    def test_scan_and_restart_library_actions_and_summaries(self) -> None:
        for name, label, needs_confirm in (
            ("scan-library-tags", "Scan library tags", False),
            ("scan-library-art", "Scan library art", False),
            ("restart-sweep", "Restart tag sweep", True),
            ("restart-art-sweep", "Restart art sweep", True),
        ):
            with self.subTest(action=name):
                action = self.manifest.actions[name]
                self.assertEqual(action.scope, dk_actions.ActionScope.GLOBAL)
                self.assertEqual(action.group, "Library")
                self.assertEqual(action.label, label)
                if needs_confirm:
                    self.assertIsNotNone(action.confirm)
                else:
                    self.assertIsNone(action.confirm)

        self.assertEqual(
            dk_manifest.render_summary(
                self.manifest,
                "tags dirty 2 · art findings 1 · undo tags 0 · undo art 0",
                0,
                action="scan-album",
            ),
            "2 dirty tracks, 1 art finding",
        )
        self.assertEqual(
            dk_manifest.render_summary(
                self.manifest,
                "albums 10 · dirty albums 3 · skipped 1 · tracks 100"
                " · dirty tracks 9 · errors 0",
                0,
                action="scan-library-tags",
            ),
            "10 albums scanned, 3 dirty, 0 errors",
        )
        self.assertEqual(
            dk_manifest.render_summary(
                self.manifest,
                "scanned 10 · skipped 1 · find would search 2 · errors 0",
                0,
                action="scan-library-art",
            ),
            "10 albums scanned, 2 need cover search, 0 errors",
        )

    def test_cover_sources_toml_switches_declared_and_in_app_declaration(self) -> None:
        expected = (
            ("source_apple", "Apple / iTunes", "apple"),
            ("source_caa", "MusicBrainz / Cover Art Archive", "cover_art_archive"),
            ("source_discogs", "Discogs", "discogs"),
            ("source_deezer", "Deezer", "deezer"),
        )
        self.assertEqual(len(self.manifest.toml_switches), 4)
        for spec, (switch_id, label, section) in zip(
            self.manifest.toml_switches, expected, strict=True
        ):
            self.assertEqual(spec.id, switch_id)
            self.assertEqual(spec.label, label)
            self.assertEqual(spec.group, "Cover sources")
            self.assertEqual(spec.target, "~/.config/tagsmith/sources.toml")
            self.assertEqual(spec.section, section)
            self.assertEqual(spec.key, "enabled")
            self.assertTrue(spec.default)

        decl = dk_app_layout.settings_document(
            self.manifest, "/usr/bin/python3", Path("/dock/dock.py"), None
        )
        raw_switches = decl.get("toml_switches")
        assert isinstance(raw_switches, list)
        self.assertEqual(
            [entry["id"] for entry in raw_switches], [e[0] for e in expected]
        )


class Entry8RealAlbumTest(AlbumCase):
    """End-to-end tests running scan-album, use-track-cover, and undo-track-tags."""

    def test_scan_album_is_read_only_and_reports_dirty_tags_and_art_findings(
        self,
    ) -> None:
        album = self.root / "Scan Album"
        build_album(album)
        scanned = self.run_action("scan-album", album)
        self.assertEqual(scanned.code, 0, scanned.stdout)
        self.assertEqual(scanned.values["tags_dirty"], "2")
        self.assertGreater(int(scanned.values["art_findings"]), 0)
        self.assertEqual(scanned.values["undo_tags"], "0")
        self.assertEqual(scanned.values["undo_art"], "0")
        self.assertFalse((album / ".tagsmith").exists())
        self.assertFalse((album / ".tagsmith-art").exists())

    def test_use_track_cover_and_undo_track_tags_on_real_album(self) -> None:
        album = self.root / "Track Actions Album"
        build_album(album, jpeg((150, 150)))
        fixed = self.run_action("run", album)
        self.assertEqual(fixed.code, 0, fixed.stdout)

        track = album / "01.mp3"
        argv = dk_argv.action_argv(
            self.manifest.actions["use-track-cover"],
            self.manifest.tool_dir,
            album,
            {"": sys.executable},
            file=track,
        )
        done = run_bounded(
            [argv[0], "-I", "-B", *argv[1:]],
            timeout=dock_case.RUN_TIMEOUT_SECONDS,
            env=self.env,
            cwd=self.root,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        values = dk_manifest.summary_values(
            self.manifest, done.stdout, action="use-track-cover"
        )
        self.assertEqual(values["errors"], "0")

        # Undo art runs until tags can be undone on a single track.
        while True:
            undone_art = self.run_action("undo-art", album)
            self.assertEqual(undone_art.code, 0, undone_art.stdout)
            if undone_art.values["undo_art"] == "0":
                break

        undo_argv = dk_argv.action_argv(
            self.manifest.actions["undo-track-tags"],
            self.manifest.tool_dir,
            album,
            {"": sys.executable},
            file=track,
        )
        undone_track = run_bounded(
            [undo_argv[0], "-I", "-B", *undo_argv[1:]],
            timeout=dock_case.RUN_TIMEOUT_SECONDS,
            env=self.env,
            cwd=self.root,
        )
        self.assertEqual(undone_track.returncode, 0, undone_track.stderr)
        track_values = dk_manifest.summary_values(
            self.manifest, undone_track.stdout, action="undo-track-tags"
        )
        self.assertEqual(track_values["undone"], "1")
        self.assertEqual(track_values["errors"], "0")


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
