"""Tests for ``[identify]`` rules, ``acoustid_api_key`` storage, and Dock identify actions."""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import unittest
from http import HTTPStatus
from pathlib import Path
from unittest import mock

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
import ta_sources_config  # noqa: E402 - on sys.path through dock_case
import td_dispatch  # noqa: E402 - dock/src inserted above
import td_identify_page  # noqa: E402 - dock/src inserted above
import td_rules_codec  # noqa: E402 - dock/src inserted above
import td_rules_page  # noqa: E402 - dock/src inserted above
import td_rules_server  # noqa: E402 - dock/src inserted above
import td_sources_codec  # noqa: E402 - dock/src inserted above
from dock_case import ACTIONS  # noqa: E402 - in tests/
from ts_errors import ConfigError  # noqa: E402 - on sys.path through dock_case


def _symlink_or_skip(
    case: unittest.TestCase,
    link: Path,
    target: Path | str,
    *,
    target_is_directory: bool = False,
) -> None:
    """Create a symlink or skip the test on unprivileged Windows (WinError 1314)."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            case.skipTest("symlinks require privilege on Windows")
        raise


class IdentifyRulesAndSourcesTest(unittest.TestCase):
    """``[identify]`` rules round-trip and mode-0600 ``acoustid_api_key`` storage."""

    def test_identify_section_round_trips_and_omits_defaults(self) -> None:
        default_state = td_rules_codec.rules_state_from_text(None)
        self.assertEqual(
            default_state["identify"],
            {
                "auto_apply": False,
                "auto_pick_min_score": 0.85,
                "auto_pick_margin": 0.1,
                "genre_policy": "keep_existing",
                "write_musicbrainz_ids": True,
                "preferred_countries": [],
                "preferred_formats": [],
            },
        )
        self.assertNotIn("[identify]", td_rules_codec.render_rules_toml(default_state))

        sample = (
            "schema = 1\n\n"
            "[identify]\n"
            "auto_apply = true\n"
            "auto_pick_min_score = 0.9\n"
            "auto_pick_margin = 0.15\n"
            'genre_policy = "musicbrainz"\n'
            "write_musicbrainz_ids = false\n"
            'preferred_countries = ["US", "GB"]\n'
            'preferred_formats = ["Digital Media", "CD"]\n'
        )
        state = td_rules_codec.rules_state_from_text(sample)
        expected = {
            "auto_apply": True,
            "auto_pick_min_score": 0.9,
            "auto_pick_margin": 0.15,
            "genre_policy": "musicbrainz",
            "write_musicbrainz_ids": False,
            "preferred_countries": ["US", "GB"],
            "preferred_formats": ["Digital Media", "CD"],
        }
        self.assertEqual(state["identify"], expected)
        rendered = td_rules_codec.render_rules_toml(state)
        self.assertIn("[identify]", rendered)
        self.assertNotIn("acoustid_api_key", rendered)
        self.assertEqual(
            td_rules_codec.rules_state_from_text(rendered)["identify"], expected
        )

        for bad in (
            {"identify": "not-a-table"},
            {"identify": {"auto_apply": "yes"}},
            {"identify": {"auto_pick_min_score": 1.5}},
            {"identify": {"genre_policy": "invalid"}},
            {"identify": {"acoustid_api_key": "must-never-live-in-rules"}},
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError):
                    td_rules_codec.render_rules_toml(bad)

        html = td_rules_page.render_editor_html("tok", nonce="n")
        for control_id in (
            'data-tab="identify"',
            "identify-auto-apply",
            "identify-min-score",
            "identify-margin",
            "identify-genre-policy",
            "identify-write-mbids",
            "identify-countries",
            "identify-formats",
        ):
            self.assertIn(control_id, html)
        self.assertNotIn("identify-acoustid-key", html)
        self.assertNotIn("btn-save-acoustid-key", html)

    def test_acoustid_api_key_saved_mode_0600_preserving_sources_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            rules_path = root / "tagsmith" / "rules.toml"
            sources_path = root / "tagsmith" / "sources.toml"
            sources_path.parent.mkdir(parents=True)
            sources_path.write_bytes(
                (
                    "# keep this comment\n"
                    'contact = "me@example.invalid"\n\n'
                    "[apple]\n"
                    "enabled = false\n\n"
                    "[discogs]\n"
                    "enabled = true\n"
                    'token = "disc-tok-123"\n'
                ).encode("utf-8")
            )
            sources_path.chmod(0o600)

            td_sources_codec.save_acoustid_api_key(sources_path, "acoustid-secret-99")
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(sources_path.stat().st_mode), 0o600)
            text = sources_path.read_text(encoding="utf-8")
            self.assertIn("# keep this comment", text)
            self.assertIn('contact = "me@example.invalid"', text)
            self.assertIn("enabled = false", text)
            self.assertIn('token = "disc-tok-123"', text)
            self.assertIn('acoustid_api_key = "acoustid-secret-99"', text)
            parsed = ta_sources_config.parse_sources(text)
            self.assertIsNotNone(parsed.acoustid_api_key)
            self.assertIsNotNone(parsed.discogs_token)
            self.assertFalse(parsed.enabled[ta_sources_config.SourceName.APPLE])
            self.assertTrue(
                td_sources_codec.has_acoustid_api_key(
                    sources_path, {"XDG_CONFIG_HOME": str(root)}
                )
            )

            td_sources_codec.save_acoustid_api_key(sources_path, "acoustid-updated-00")
            updated = sources_path.read_text(encoding="utf-8")
            self.assertEqual(updated.count("acoustid_api_key ="), 1)
            self.assertNotIn("acoustid-secret-99", updated)
            self.assertIn('token = "disc-tok-123"', updated)

            for bad_key in ("bad\nsecret", "   ", 123):
                with self.assertRaises(ConfigError) as ctx:
                    td_sources_codec.save_acoustid_api_key(sources_path, bad_key)
                self.assertNotIn("bad\nsecret", str(ctx.exception))

            link = root / "tagsmith" / "link.toml"
            _symlink_or_skip(self, link, sources_path)
            with self.assertRaises(ConfigError):
                td_sources_codec.save_acoustid_api_key(link, "new-key-99")

            app = td_rules_server.RulesEditorApp(
                rules_path,
                {"XDG_CONFIG_HOME": str(root)},
                "tok-sec",
                host="127.0.0.1:43212",
            )
            headers = {
                "Host": "127.0.0.1:43212",
                "Origin": "http://127.0.0.1:43212",
                "X-Tagsmith-Token": "tok-sec",
            }
            got = json.loads(app.handle_get("/api/rules", headers).body)
            self.assertNotIn("acoustid_key_configured", got)
            self.assertNotIn("acoustid-updated-00", json.dumps(got))
            self.assertEqual(
                app.handle_post(
                    "/api/acoustid-key",
                    headers,
                    b'{"acoustid_api_key":"nope"}',
                ).status,
                HTTPStatus.NOT_FOUND,
            )
            self.assertFalse(rules_path.exists())
            self.assertFalse(
                td_sources_codec.has_acoustid_api_key(
                    root / "missing.toml", {"XDG_CONFIG_HOME": str(root)}
                )
            )


class IdentifyDockActionsAndDispatchTest(unittest.TestCase):
    """Manifest declarations, summaries, and ``td_dispatch`` wiring for identify."""

    def setUp(self) -> None:
        self.manifest = dk_manifest.load_manifest(dock.MANIFEST)

    def test_identify_more_and_library_manifest_actions(self) -> None:
        for name, label, expected_group, expected_subgroup, needs_confirm in (
            ("identify-album", "Identify album", "More", "Identify", False),
            ("review-identify", "Review match…", "More", "Identify", False),
            ("undo-identify", "Undo identify", "Undo", None, True),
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

        for name, label, needs_confirm in (
            ("identify-scan-library", "Scan library identify", False),
            ("identify-find-library", "Find library matches", True),
            ("review-identify-library", "Review pending matches…", False),
            ("identify-restart-sweep", "Restart identify sweep", True),
            ("identify-auto-apply", "Auto-apply clear matches", True),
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

        cases = (
            (
                "identify-album",
                "candidates 3 · auto-pick 1 · degraded 0 · undo tags 0 · undo art 0",
                "3 candidates, 1 auto-pick, 0 degraded, 0 review",
            ),
            (
                "review-identify",
                "identify review: applied 2 · dismissed 1 · remaining 0",
                "2 applied, 1 dismissed, 0 remaining",
            ),
            (
                "undo-identify",
                "undone 2 · unchanged 0 · already undone 0 · errors 0 · undo tags 0 · undo art 0",
                "2 tracks restored, 0 errors",
            ),
            (
                "identify-scan-library",
                "scanned 4 · identified 2 · missing mbids 2 · pending 1 · skipped 0 · errors 0",
                "4 albums scanned, 2 missing MBIDs, 1 pending, 0 errors",
            ),
            (
                "identify-find-library",
                "proposed 2 · auto-pick ready 1 · already identified 1 · nothing found 0 · failed 0 · skipped done 0 · skipped linked 0 · remaining 0 · stop finished",
                "2 proposed, 1 auto-pick ready, 0 failed, 0 remaining",
            ),
            (
                "identify-auto-apply",
                "visited 3 · skipped done 0 · skipped no proposal 1 · skipped ambiguous 1 · skipped linked 0 · remaining 0 · stop finished",
                "3 albums visited, 1 ambiguous, 0 remaining",
            ),
        )
        for action_name, line, expected in cases:
            with self.subTest(action=action_name):
                self.assertEqual(
                    dk_manifest.render_summary(
                        self.manifest, line, 0, action=action_name
                    ),
                    expected,
                )

    def test_dispatch_routes_all_identify_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "Artist" / "Album"
            lib = root / "Library"
            captured: list[list[str]] = []

            def fake_capture(argv: list[str]) -> tuple[int, str]:
                captured.append(argv)
                return (
                    0,
                    json.dumps(
                        {
                            "candidates": [{"mbid": "m1"}],
                            "auto_pick_mbid": "m1",
                            "degraded_reason": None,
                        }
                    ),
                )

            out = io.StringIO()
            with mock.patch("sys.stdout", out):
                code = td_dispatch.main(
                    ["--dispatch", "identify-album", "--item", str(album)],
                    capture_runner=fake_capture,
                )
            self.assertEqual(code, 0)
            self.assertIn("identify", captured[0])
            self.assertIn("--mode", captured[0])
            self.assertIn("find", captured[0])
            self.assertIn("candidates 1", out.getvalue())

            review_calls: list[dict[str, object]] = []

            def fake_review(**kwargs: object) -> int:
                review_calls.append(kwargs)
                return 0

            self.assertEqual(
                td_dispatch.main(
                    ["--dispatch", "review-identify", "--item", str(album)],
                    identify_review_fn=fake_review,
                ),
                0,
            )
            self.assertEqual(review_calls[-1]["album"], album)
            self.assertIsNone(review_calls[-1]["library"])

            self.assertEqual(
                td_dispatch.main(
                    ["--dispatch", "review-identify-library", "--library", str(lib)],
                    identify_review_fn=fake_review,
                ),
                0,
            )
            self.assertEqual(review_calls[-1]["library"], lib)
            self.assertIsNone(review_calls[-1]["album"])

            for mode, expected_tokens, expects_refresh in (
                (
                    "undo-identify",
                    ("identify", "--mode", "undo", "--pending", "--progress-lines"),
                    True,
                ),
                ("identify-scan-library", ("identify-sweep", "--mode", "scan"), False),
                ("identify-find-library", ("identify-sweep", "--mode", "find"), False),
                (
                    "identify-restart-sweep",
                    ("identify-sweep", "--mode", "find", "--restart"),
                    False,
                ),
                (
                    "identify-auto-apply",
                    ("identify-sweep", "--mode", "apply", "--auto-apply"),
                    True,
                ),
            ):
                with self.subTest(mode=mode):
                    seen: list[list[str]] = []
                    refreshed: list[Path] = []
                    args = (
                        ["--dispatch", mode, "--item", str(album), "--auto-tag-refresh"]
                        if mode == "undo-identify"
                        else [
                            "--dispatch",
                            mode,
                            "--library",
                            str(lib),
                            "--auto-tag-refresh",
                        ]
                    )

                    def rec(cmd: list[str], s: list[list[str]] = seen) -> int:
                        s.append(cmd)
                        return 0

                    def ref(p: Path, r: list[Path] = refreshed) -> int:
                        r.append(p)
                        return 0

                    rc = td_dispatch.main(args, runner=rec, refresh_fn=ref)
                    self.assertEqual(rc, 0)
                    for token in expected_tokens:
                        self.assertIn(token, seen[0])
                    self.assertEqual("--changed-list" in seen[0], expects_refresh)
                    self.assertEqual(len(refreshed), 1 if expects_refresh else 0)

    def test_identify_page_renders_required_controls_and_escapes_nonce(self) -> None:
        html = td_identify_page.render_identify_page(csrf_token='tok"&<>', nonce='n1"x')
        self.assertIn('content="tok&quot;&amp;&lt;&gt;"', html)
        self.assertIn('nonce="n1&quot;x"', html)
        for element_id in (
            "album-queue",
            "candidate-list",
            "diff-body",
            "mbid-input",
            "btn-fetch-mbid",
            "btn-apply",
            "btn-dismiss",
            "btn-next",
            "btn-close",
        ):
            self.assertIn(f'id="{element_id}"', html)


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
