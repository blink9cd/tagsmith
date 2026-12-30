"""Entry 4 tests for Dock health actions, dispatch, manifest, and rules editor."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from http import HTTPStatus
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_DOCK_DIR = _HERE.parent
_SRC_DIR = _DOCK_DIR / "src"
for _entry in (str(_HERE), str(_SRC_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import dock_case  # noqa: E402, F401 - puts dock, dock_kit, and tools on sys.path
import dk_actions  # noqa: E402 - on sys.path through dock_case
import dk_manifest  # noqa: E402 - on sys.path through dock_case
import dock  # noqa: E402 - on sys.path through dock_case
import td_dispatch  # noqa: E402 - dock/src inserted above
import td_health  # noqa: E402 - dock/src inserted above
import td_rules_codec  # noqa: E402 - dock/src inserted above
import td_rules_page  # noqa: E402 - dock/src inserted above
import td_rules_server  # noqa: E402 - dock/src inserted above
from dock_case import ACTIONS, AlbumCase, build_album  # noqa: E402 - in tests/
from mutagen.id3 import ID3, TCON  # noqa: E402 - a project dependency


class HealthDispatchTest(unittest.TestCase):
    """Verify ``td_health`` argv builders and ``td_dispatch`` routing for all 7 health modes."""

    def test_health_item_and_global_argv_builders(self) -> None:
        script = Path("/tool/tagsmith.py")
        album = Path("/Music/Band/Record")
        lib = Path("/Music")

        expected_item = {
            "health-scan-album": (
                [
                    "py",
                    str(script),
                    "health",
                    "--album",
                    str(album),
                    "--mode",
                    "scan",
                    "--progress-lines",
                ],
                False,
            ),
            "health-gain-album": (
                [
                    "py",
                    str(script),
                    "health",
                    "--album",
                    str(album),
                    "--mode",
                    "apply",
                    "--check",
                    "gain",
                    "--progress-lines",
                ],
                True,
            ),
            "health-undo-gain-album": (
                [
                    "py",
                    str(script),
                    "health",
                    "--album",
                    str(album),
                    "--mode",
                    "undo",
                    "--check",
                    "gain",
                    "--progress-lines",
                ],
                True,
            ),
            "health-genres-album": (
                [
                    "py",
                    str(script),
                    "health",
                    "--album",
                    str(album),
                    "--mode",
                    "apply",
                    "--check",
                    "genres",
                    "--progress-lines",
                ],
                True,
            ),
        }
        for mode, expected in expected_item.items():
            with self.subTest(mode=mode):
                self.assertEqual(
                    td_health.health_item_argv(mode, album, python="py", script=script),
                    expected,
                )

        expected_global = {
            "health-scan-library": (
                ["py", str(script), "health", "--library", str(lib), "--mode", "scan"],
                False,
            ),
            "health-gain-library": (
                [
                    "py",
                    str(script),
                    "health",
                    "--library",
                    str(lib),
                    "--mode",
                    "apply",
                    "--check",
                    "gain",
                ],
                True,
            ),
            "health-genres-library": (
                [
                    "py",
                    str(script),
                    "health",
                    "--library",
                    str(lib),
                    "--mode",
                    "apply",
                    "--check",
                    "genres",
                ],
                True,
            ),
        }
        for mode, expected in expected_global.items():
            with self.subTest(mode=mode):
                self.assertEqual(
                    td_health.health_global_argv(mode, lib, python="py", script=script),
                    expected,
                )

        with self.assertRaises(ValueError):
            td_health.health_item_argv("health-scan-library", album, script=script)
        with self.assertRaises(ValueError):
            td_health.health_global_argv("health-scan-album", lib, script=script)

    def test_dispatch_item_health_modes_respect_tag_refresh(self) -> None:
        album = "/Music/Band/Record"
        for mode, expects_refresh in (
            ("health-scan-album", False),
            ("health-gain-album", True),
            ("health-undo-gain-album", True),
            ("health-genres-album", True),
        ):
            with self.subTest(mode=mode):
                seen: list[list[str]] = []
                refreshed: list[Path] = []

                def record_argv(argv: list[str], target: list[list[str]] = seen) -> int:
                    target.append(argv)
                    return 0

                def record_refresh(path: Path, target: list[Path] = refreshed) -> int:
                    target.append(path)
                    return 0

                code = td_dispatch.main(
                    ["--dispatch", mode, "--item", album, "--auto-tag-refresh"],
                    runner=record_argv,
                    refresh_fn=record_refresh,
                )
                self.assertEqual(code, 0)
                self.assertEqual(len(seen), 1)
                self.assertIn("health", seen[0])
                self.assertIn("--album", seen[0])
                self.assertEqual("--changed-list" in seen[0], expects_refresh)
                self.assertEqual(len(refreshed), 1 if expects_refresh else 0)

    def test_dispatch_global_health_modes_respect_tag_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp).resolve()
            for mode, expects_refresh in (
                ("health-scan-library", False),
                ("health-gain-library", True),
                ("health-genres-library", True),
            ):
                with self.subTest(mode=mode):
                    seen: list[list[str]] = []
                    refreshed: list[Path] = []

                    def record_argv(
                        argv: list[str], target: list[list[str]] = seen
                    ) -> int:
                        target.append(argv)
                        return 0

                    def record_refresh(
                        path: Path, target: list[Path] = refreshed
                    ) -> int:
                        target.append(path)
                        return 0

                    code = td_dispatch.main(
                        [
                            "--dispatch",
                            mode,
                            "--library",
                            str(lib),
                            "--auto-tag-refresh",
                        ],
                        runner=record_argv,
                        refresh_fn=record_refresh,
                    )
                    self.assertEqual(code, 0)
                    self.assertEqual(len(seen), 1)
                    self.assertIn("health", seen[0])
                    self.assertIn("--library", seen[0])
                    self.assertIn(str(lib), seen[0])
                    self.assertEqual("--changed-list" in seen[0], expects_refresh)
                    self.assertEqual(len(refreshed), 1 if expects_refresh else 0)


class Entry4ManifestAndRulesEditorTest(unittest.TestCase):
    """Verify Entry 4 manifest declarations, summaries, and Edit rules UI/API."""

    def setUp(self) -> None:
        self.manifest = dk_manifest.load_manifest(dock.MANIFEST)

    def test_library_health_actions_and_summaries(self) -> None:
        for name, label, needs_confirm in (
            ("health-scan-library", "Library health scan", False),
            ("health-gain-library", "Fix library gain", True),
            ("health-genres-library", "Apply genre map to library", True),
        ):
            with self.subTest(action=name):
                action = self.manifest.actions[name]
                self.assertEqual(action.scope, dk_actions.ActionScope.GLOBAL)
                self.assertEqual(action.group, "Library")
                self.assertEqual(action.label, label)
                self.assertIn("{settings}", action.command)
                if needs_confirm:
                    self.assertIsNotNone(action.confirm)
                else:
                    self.assertIsNone(action.confirm)

        scan_line = (
            "albums 4 · corrupt 1 · fake320 2 · gain 3 · "
            "duplicates 1 · genres 5 · unmapped 2"
        )
        scan_vals = dk_manifest.summary_values(
            self.manifest, scan_line, action="health-scan-library"
        )
        self.assertEqual(scan_vals["albums"], "4")
        self.assertEqual(scan_vals["corrupt"], "1")
        self.assertEqual(scan_vals["fake320"], "2")
        self.assertEqual(scan_vals["gain"], "3")
        self.assertEqual(scan_vals["duplicates"], "1")
        self.assertEqual(scan_vals["genres"], "5")
        self.assertEqual(scan_vals["unmapped"], "2")
        self.assertEqual(scan_vals["look"], "9")

        for action_name in ("health-gain-library", "health-genres-library"):
            with self.subTest(action=action_name):
                self.assertEqual(
                    dk_manifest.render_summary(
                        self.manifest,
                        "changed 3 · unchanged 1 · errors 0",
                        0,
                        action=action_name,
                    ),
                    "3 changed, 1 unchanged, 0 errors",
                )

    def test_more_album_health_actions_and_summaries(self) -> None:
        for name, label, expected_group, expected_subgroup, needs_confirm in (
            ("health-scan-album", "Health scan", "More", "Inspect", False),
            ("health-gain-album", "Fix album gain", "More", "Health", True),
            ("health-undo-gain-album", "Undo album gain", "Undo", None, True),
            ("health-genres-album", "Apply genre map", "More", "Health", True),
        ):
            with self.subTest(action=name):
                action = self.manifest.actions[name]
                self.assertEqual(action.scope, dk_actions.ActionScope.ITEM)
                self.assertEqual(action.group, expected_group)
                self.assertEqual(action.subgroup, expected_subgroup)
                self.assertEqual(action.label, label)
                self.assertTrue(action.offer_without_record)
                self.assertEqual(action.offered_on, ACTIONS)
                if needs_confirm:
                    assert action.confirm is not None
                    self.assertIn("{item_name}", action.confirm)
                else:
                    self.assertIsNone(action.confirm)

        scan_vals = dk_manifest.summary_values(
            self.manifest,
            "albums 1 · corrupt 0 · fake320 0 · gain 1 · duplicates 0 · "
            "genres 2 · unmapped 1 · undo tags 1 · undo art 0",
            action="health-scan-album",
        )
        self.assertEqual(scan_vals["gain"], "1")
        self.assertEqual(scan_vals["undo_tags"], "1")
        self.assertEqual(scan_vals["look"], "2")

        self.assertEqual(
            dk_manifest.render_summary(
                self.manifest,
                "changed 2 · unchanged 0 · errors 0 · undo tags 1 · undo art 0",
                0,
                action="health-genres-album",
            ),
            "2 changed, 0 unchanged, 0 errors",
        )
        self.assertEqual(
            dk_manifest.render_summary(
                self.manifest,
                "undone 2 · unchanged 0 · errors 0 · undo tags 0 · undo art 0",
                0,
                action="health-undo-gain-album",
            ),
            "2 undone, 0 unchanged, 0 errors",
        )

    def test_rules_editor_page_and_api_expose_health_and_genres(self) -> None:
        html = td_rules_page.render_editor_html("tok", nonce="n1")
        for control_id in (
            "health-gain-db",
            "health-min-kbps",
            "health-cutoff-hz",
            "genres-canonical",
            "genres-map",
        ):
            self.assertIn(control_id, html)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            rules_path = root / "tagsmith" / "rules.toml"
            app = td_rules_server.RulesEditorApp(
                rules_path,
                {"XDG_CONFIG_HOME": str(root)},
                "tok-4",
                host="127.0.0.1:43211",
            )
            headers = {
                "Host": "127.0.0.1:43211",
                "Origin": "http://127.0.0.1:43211",
                "X-Tagsmith-Token": "tok-4",
            }
            state = td_rules_codec.rules_state_from_text(None)
            state["health"] = {
                "gain_target_db": 98.0,
                "fake_320_min_kbps": 256,
                "fake_320_cutoff_hz": 16500,
            }
            state["genres"] = {
                "canonical": ["Pop Punk"],
                "map": {"Punk-Pop": "Pop Punk"},
            }
            resp = app.handle_post(
                "/api/save",
                headers,
                json.dumps({"mode": "form", "state": state}).encode("utf-8"),
            )
            self.assertEqual(resp.status, HTTPStatus.OK)
            saved_text = rules_path.read_text(encoding="utf-8")
            self.assertIn("gain_target_db = 98.0", saved_text)
            self.assertIn('"Punk-Pop" = "Pop Punk"', saved_text)


class Entry4RealAlbumTest(AlbumCase):
    """End-to-end test running ``health-genres-album`` on a real synthetic album."""

    def test_health_genres_album_rewrites_tcon_and_sets_undo_tags(self) -> None:
        album = self.root / "Health Genres Album"
        build_album(album)
        for track in sorted(album.glob("*.mp3")):
            tag = ID3(track)
            tag.add(TCON(encoding=3, text=["Punk-Pop"]))
            tag.save(track, v2_version=4)

        original_rules = self.rules.read_text(encoding="utf-8")
        self.addCleanup(
            lambda: self.rules.write_text(
                original_rules, encoding="utf-8", newline="\n"
            )
        )
        self.rules.write_text(
            original_rules
            + '\n[genres]\ncanonical = ["Pop Punk"]\n\n'
            + '[genres.map]\n"Punk-Pop" = "Pop Punk"\n',
            encoding="utf-8",
            newline="\n",
        )

        applied = self.run_action("health-genres-album", album)
        self.assertEqual(applied.code, 0, applied.stdout)
        self.assertEqual(applied.values["changed"], "2")
        self.assertEqual(applied.values["errors"], "0")
        self.assertEqual(applied.values["undo_tags"], "0")
        self.assertTrue((album / ".tagsmith-health" / "genres").is_dir())
        for track in sorted(album.glob("*.mp3")):
            self.assertEqual(ID3(track).getall("TCON")[0].text, ["Pop Punk"])


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
