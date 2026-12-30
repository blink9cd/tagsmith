"""Tests for tagsmith's Dock GUI manifest: Discogs secret, settings, and global actions.

Verifies that ``tagsmith.dock.json`` declares the native Secret Entry Sheet for the
Discogs token (written at mode 0600 to ``~/.config/tagsmith/sources.toml`` with zero
secret bytes ever entering the manifest), declares the ``library_path`` and
``auto_tag_refresh`` settings, and exposes the global ``sweep`` and ``edit-rules``
toolbar actions with working summary patterns.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import dock_case  # noqa: E402, F401 - puts dock and dock_kit on sys.path
import dk_actions  # noqa: E402 - on sys.path through dock_case
import dk_manifest  # noqa: E402 - on sys.path through dock_case
import dock  # noqa: E402 - on sys.path through dock_case


class DockManifestGuiTest(unittest.TestCase):
    """Verify tagsmith.dock.json GUI parity declarations."""

    def setUp(self) -> None:
        self.manifest = dk_manifest.load_manifest(dock.MANIFEST)

    def test_discogs_token_secret_uses_native_sheet_and_sources_toml(self) -> None:
        by_id = {spec.id: spec for spec in self.manifest.secrets}
        self.assertIn("discogs_token", by_id)
        secret = by_id["discogs_token"]
        self.assertEqual(secret.format, "toml_key")
        self.assertEqual(secret.target, "~/.config/tagsmith/sources.toml")
        self.assertEqual(secret.section, "discogs")
        self.assertEqual(secret.key, "token")
        self.assertIsNotNone(secret.help)
        import ta_sources_config

        expected = ta_sources_config.default_sources_path({"HOME": str(Path.home())})
        self.assertEqual(Path(secret.target).expanduser(), expected)

    def test_settings_declare_library_path_and_auto_tag_refresh(self) -> None:
        by_key = {spec.key: spec for spec in self.manifest.settings}
        self.assertEqual(set(by_key), {"library_path", "auto_tag_refresh"})
        self.assertEqual(by_key["library_path"].kind, "folder")
        self.assertEqual(by_key["library_path"].default_hint, "~/Music/Albums")
        self.assertEqual(by_key["auto_tag_refresh"].kind, "switch")

    def test_global_actions_declare_sweep_and_edit_rules(self) -> None:
        sweep = self.manifest.actions["sweep"]
        self.assertEqual(sweep.scope, dk_actions.ActionScope.GLOBAL)
        self.assertEqual(sweep.label, "Sweep tags")
        self.assertIsNotNone(sweep.confirm)
        self.assertIn("{settings}", sweep.command)

        editor = self.manifest.actions["edit-rules"]
        self.assertEqual(editor.scope, dk_actions.ActionScope.GLOBAL)
        self.assertEqual(editor.label, "Edit rules")
        self.assertIsNone(editor.confirm)

    def test_sweep_summary_matches_apply_counts_line(self) -> None:
        line = (
            "visited 3 · skipped clean 10 · skipped done 2 · "
            "skipped linked 0 · remaining 1 · stop limit"
        )
        self.assertEqual(
            dk_manifest.render_summary(self.manifest, line, 0, action="sweep"),
            "3 albums visited, 1 remaining",
        )
        held_line = (
            "visited 1 · skipped clean 0 · held back 2 · skipped done 0 · "
            "skipped linked 0 · remaining 0 · stop finished"
        )
        self.assertEqual(
            dk_manifest.render_summary(self.manifest, held_line, 0, action="sweep"),
            "1 album visited, 0 remaining",
        )

    def test_edit_rules_summary_matches_saved_and_unchanged(self) -> None:
        self.assertEqual(
            dk_manifest.render_summary(
                self.manifest,
                "rules: saved · ~/.config/tagsmith/rules.toml",
                0,
                action="edit-rules",
            ),
            "rules saved",
        )
        self.assertEqual(
            dk_manifest.render_summary(
                self.manifest,
                "rules: unchanged · ~/.config/tagsmith/rules.toml",
                0,
                action="edit-rules",
            ),
            "rules unchanged",
        )


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
