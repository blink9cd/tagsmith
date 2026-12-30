"""Tests for dock manifest contracts, rules-editor security, and compound actions."""

from __future__ import annotations

import contextlib
import io
import json
import re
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

import dock_case  # noqa: E402, F401 - puts dock and shared libraries on sys.path
import atomic_write  # noqa: E402 - on sys.path through dock_case
import dk_manifest  # noqa: E402 - on sys.path through dock_case
import dock  # noqa: E402 - on sys.path through dock_case
import td_compound  # noqa: E402 - dock/src inserted above
import td_rules_page  # noqa: E402 - dock/src inserted above
import td_rules_server  # noqa: E402 - dock/src inserted above
import td_sources_codec  # noqa: E402 - dock/src inserted above
from ts_errors import ConfigError  # noqa: E402 - on sys.path via td_rules_codec


class ManifestContractsTest(unittest.TestCase):
    """Manifest fixes: undo-identify, native acoustid secret, offered_on '*', UX."""

    def setUp(self) -> None:
        self.raw_text = dock.MANIFEST.read_text(encoding="utf-8")
        self.raw = json.loads(self.raw_text)
        self.manifest = dk_manifest.load_manifest(dock.MANIFEST)

    def test_undo_identify_record_pattern_and_tracks_override(self) -> None:
        assert self.manifest.record is not None
        pattern = re.compile(self.manifest.record.pattern)
        self.assertIsNotNone(pattern.match("backup: .tagsmith-identify/run-1/"))
        self.assertIsNotNone(pattern.match("backup: .tagsmith-art/run-1/"))
        self.assertIsNotNone(pattern.match("backup: .tagsmith/run-1/"))
        undo_id = self.manifest.actions["undo-identify"]
        undo_tags = self.manifest.actions["undo-tags"]
        self.assertEqual(undo_id.tracks, undo_tags.tracks)

    def test_acoustid_api_key_is_native_secret(self) -> None:
        by_id = {secret.id: secret for secret in self.manifest.secrets}
        self.assertIn("acoustid_api_key", by_id)
        secret = by_id["acoustid_api_key"]
        self.assertEqual(secret.format, "toml_key")
        self.assertEqual(secret.target, "~/.config/tagsmith/sources.toml")
        self.assertIsNone(secret.section)
        self.assertEqual(secret.key, "acoustid_api_key")

    def test_manifest_uses_offered_on_wildcard_and_stays_compact(self) -> None:
        self.assertLess(len(self.raw_text.encode("utf-8")), 60_000)
        self.assertEqual(self.raw["actions"]["undo-art"]["offered_on"], "*")
        self.assertEqual(self.raw["actions"]["undo-identify"]["offered_on"], "*")

    def test_health_undo_genres_album_action_declared(self) -> None:
        action = self.manifest.actions["health-undo-genres-album"]
        self.assertEqual(action.label, "Undo genre map")
        self.assertEqual(action.group, "Undo")
        self.assertTrue(action.offer_without_record)
        self.assertIsNotNone(action.confirm)
        rendered = dk_manifest.render_summary(
            self.manifest,
            "undone 3 · unchanged 1 · errors 0 · undo tags 0 · undo art 0",
            0,
            action="health-undo-genres-album",
        )
        self.assertEqual(rendered, "3 undone, 1 unchanged, 0 errors")

    def test_undo_offer_when_and_because_guards(self) -> None:
        for name in ("undo-tags", "undo-track-tags"):
            because = {
                b.field: b.reason for b in self.manifest.actions[name].offer_because
            }
            self.assertEqual(because.get("undo_identify"), "Undo identify first")
        art_because = {
            b.field: b.reason for b in self.manifest.actions["undo-art"].offer_because
        }
        self.assertIn("undo_tags", art_because)
        self.assertIn("undo_identify", art_because)
        undo_id = self.manifest.actions["undo-identify"]
        self.assertEqual(undo_id.offer_when, ("undo_identify", 0))
        id_because = {b.field: b.reason for b in undo_id.offer_because}
        self.assertIn("undo_tags", id_because)
        self.assertIn("undo_art", id_because)

    def test_identify_album_summary_and_look_for_degraded_and_review(self) -> None:
        rendered = dk_manifest.render_summary(
            self.manifest,
            "candidates 2 · auto-pick 0 · degraded 1 · review 1 · undo tags 0 · undo art 0",
            0,
            action="identify-album",
        )
        self.assertEqual(rendered, "2 candidates, 0 auto-pick, 1 degraded, 1 review")
        sums = self.raw["actions"]["identify-album"]["summary"]["sums"]["look"]
        self.assertIn("degraded", sums)
        self.assertIn("review", sums)

    def test_duplicate_labels_disambiguated_and_clear_confirm_updated(self) -> None:
        self.assertEqual(
            self.manifest.actions["health-scan-library"].label, "Library health scan"
        )
        self.assertEqual(
            self.manifest.actions["health-genres-library"].label,
            "Apply genre map to library",
        )
        for name in ("clear-backups", "clear-library-backups"):
            confirm = self.manifest.actions[name].confirm or ""
            self.assertIn("identify", confirm.lower())


class RulesEditorSecurityAndIdleTest(unittest.TestCase):
    """AcoustID secret removed from HTML/HTTP, beacon close, idle release, sources codec."""

    def test_acoustid_removed_from_rules_html_and_api(self) -> None:
        html_doc = td_rules_page.render_editor_html("tok-1", nonce="n-1")
        self.assertNotIn('type="password"', html_doc)
        self.assertNotIn("/api/acoustid-key", html_doc)
        self.assertNotIn("identify-acoustid-key", html_doc)
        self.assertIn("formDirty", html_doc)
        self.assertIn('activeMode === "raw" || !formDirty', html_doc)
        self.assertIn("sendBeacon", html_doc)
        self.assertIn("pagehide", html_doc)
        self.assertNotIn("beforeunload", html_doc)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            app = td_rules_server.RulesEditorApp(
                root / "rules.toml",
                {"XDG_CONFIG_HOME": str(root)},
                "tok-1",
                host="127.0.0.1:43210",
            )
            headers = {
                "Host": "127.0.0.1:43210",
                "Origin": "http://127.0.0.1:43210",
                "X-Tagsmith-Token": "tok-1",
            }
            got = json.loads(app.handle_get("/api/rules", headers).body)
            self.assertNotIn("acoustid_key_configured", got)
            resp = app.handle_post(
                "/api/acoustid-key", headers, b'{"acoustid_api_key":"secret"}'
            )
            self.assertEqual(resp.status, HTTPStatus.NOT_FOUND)

    def test_rules_close_accepts_beacon_body_token_and_idle_releases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            app = td_rules_server.RulesEditorApp(
                root / "rules.toml",
                {"XDG_CONFIG_HOME": str(root)},
                "tok-beacon",
                host="127.0.0.1:43211",
            )
            base_headers = {
                "Host": "127.0.0.1:43211",
                "Origin": "http://127.0.0.1:43211",
            }
            bad = app.handle_post("/api/close", base_headers, b'{"token":"wrong"}')
            self.assertEqual(bad.status, HTTPStatus.FORBIDDEN)
            self.assertFalse(app.done_event.is_set())
            # Pagehide beacon schedules close_deadline without immediate shutdown; GET / cancels it.
            ph = app.handle_post(
                "/api/close",
                base_headers,
                b'{"token":"tok-beacon","reason":"pagehide"}',
            )
            self.assertEqual(ph.status, HTTPStatus.OK)
            self.assertFalse(app.done_event.is_set())
            self.assertIsNotNone(app.close_deadline)
            app.handle_get("/", base_headers)
            self.assertIsNone(app.close_deadline)
            # Edge cases for _is_pagehide_beacon.
            self.assertFalse(td_rules_server._is_pagehide_beacon(b""))
            self.assertFalse(td_rules_server._is_pagehide_beacon(b"{bad"))
            ok = app.handle_post("/api/close", base_headers, b'{"token":"tok-beacon"}')
            self.assertEqual(ok.status, HTTPStatus.OK)
            self.assertTrue(app.done_event.is_set())

            class _IdleServer:
                def __init__(self, bound: td_rules_server.RulesEditorApp) -> None:
                    self.app = bound
                    self.stopped = False

                @property
                def url(self) -> str:
                    return "http://127.0.0.1:43211/"

                def start(self) -> None:
                    pass

                def stop(self) -> None:
                    self.stopped = True

            ticks = iter([0.0, 0.0, 0.005, 10.0])
            out = io.StringIO()
            code = td_rules_server.run_rules_editor(
                rules_path=root / "rules.toml",
                environ={"XDG_CONFIG_HOME": str(root)},
                open_browser=lambda _u: None,
                server_factory=_IdleServer,
                stream=out,
                timeout_s=3540.0,
                idle_timeout_s=0.01,
                clock=lambda: next(ticks, 10.0),
            )
            self.assertEqual(code, 0)
            self.assertIn("rules: unchanged", out.getvalue())

            # Pagehide grace deadline releases _wait_for_close once grace elapses.
            grace_app = td_rules_server.RulesEditorApp(
                root / "rules.toml",
                {"XDG_CONFIG_HOME": str(root)},
                "tok-grace",
                host="127.0.0.1:43211",
                clock=lambda: 0.0,
            )
            grace_app.handle_post(
                "/api/close",
                base_headers,
                b'{"token":"tok-grace","reason":"pagehide"}',
            )
            grace_ticks = iter([0.0, 5.0])
            td_rules_server._wait_for_close(
                grace_app,
                timeout_s=3540.0,
                idle_timeout_s=300.0,
                clock=lambda: next(grace_ticks, 5.0),
            )

    def test_has_acoustid_api_key_surfaces_config_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "sources.toml"
            atomic_write.replace_text(bad, "not = [valid toml")
            with self.assertRaises(ConfigError):
                td_sources_codec.has_acoustid_api_key(bad, {})


class CompoundFixesTest(unittest.TestCase):
    """Compound backup order, malformed JSON handling, and ITEM_TIMEOUT_S."""

    def test_compound_clear_prune_and_library_include_identify_first(self) -> None:
        seen_clear: list[list[str]] = []

        def cap_clear(argv: list[str]) -> tuple[int, str]:
            seen_clear.append(argv)
            return 0, '{"found": true}'

        out = io.StringIO()
        code = td_compound.run_clear_backups(
            Path("/tmp/alb"),
            script=Path("/tmp/tagsmith.py"),
            python="py",
            capture_runner=cap_clear,
            undo_suffix_fn=lambda _p: (),
            out=out,
        )
        self.assertEqual(code, 0)
        self.assertEqual([argv[2] for argv in seen_clear], ["identify", "art", "album"])
        self.assertIn("cleared 3", out.getvalue())

        seen_prune: list[list[str]] = []

        def cap_prune(argv: list[str]) -> tuple[int, str]:
            seen_prune.append(argv)
            return 0, '{"removed": 1, "kept": 0, "errors": 0}'

        out_prune = io.StringIO()
        code = td_compound.run_prune_backups(
            Path("/tmp/alb"),
            script=Path("/tmp/tagsmith.py"),
            python="py",
            capture_runner=cap_prune,
            undo_suffix_fn=lambda _p: (),
            out=out_prune,
        )
        self.assertEqual(code, 0)
        self.assertEqual([argv[2] for argv in seen_prune], ["identify", "art", "album"])
        self.assertIn("removed 3", out_prune.getvalue())

        seen_lib: list[list[str]] = []

        def cap_lib(argv: list[str]) -> tuple[int, str]:
            seen_lib.append(argv)
            return 0, '{"cleared": 1, "refused_albums": 0, "errors": 0}'

        out_lib = io.StringIO()
        code = td_compound.run_clear_library_backups(
            Path("/tmp/lib"),
            script=Path("/tmp/tagsmith.py"),
            python="py",
            capture_runner=cap_lib,
            out=out_lib,
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            [argv[2] for argv in seen_lib], ["identify-sweep", "art-sweep", "sweep"]
        )
        self.assertIn("cleared 3", out_lib.getvalue())

    def test_compound_accept_half_rejects_malformed_json_on_zero_exit(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            result = td_compound._accept_half("tags", 0, "not-json")
        self.assertEqual(result, (0, 0, 1, 1))

        err_prune = io.StringIO()
        out_prune = io.StringIO()
        with contextlib.redirect_stderr(err_prune):
            rc_prune = td_compound.run_prune_backups(
                Path("/tmp/alb"),
                script=Path("/tmp/tagsmith.py"),
                python="py",
                capture_runner=lambda _a: (0, "not-json"),
                undo_suffix_fn=lambda _p: (),
                out=out_prune,
            )
        self.assertEqual(rc_prune, 1)
        self.assertIn("errors 3", out_prune.getvalue())
        self.assertIn("invalid JSON output", err_prune.getvalue())

        err_lib = io.StringIO()
        out_lib = io.StringIO()
        with contextlib.redirect_stderr(err_lib):
            rc_lib = td_compound.run_clear_library_backups(
                Path("/tmp/lib"),
                script=Path("/tmp/tagsmith.py"),
                python="py",
                capture_runner=lambda _a: (0, "{bad"),
                out=out_lib,
            )
        self.assertEqual(rc_lib, 1)
        self.assertIn("errors 3", out_lib.getvalue())
        self.assertIn("invalid JSON output", err_lib.getvalue())

    def test_compound_default_timeouts_use_item_timeout_s(self) -> None:
        timeouts: list[float] = []

        def fake_capture(argv: list[str], *, timeout_s: float = 0.0) -> tuple[int, str]:
            timeouts.append(timeout_s)
            return 0, '{"found": false, "removed": 0, "kept": 0, "errors": 0}'

        with mock.patch.object(td_compound, "capture_argv", side_effect=fake_capture):
            td_compound.run_clear_backups(
                Path("/tmp/alb"),
                script=Path("/tmp/tagsmith.py"),
                undo_suffix_fn=lambda _p: (),
                out=io.StringIO(),
            )
            td_compound.run_prune_backups(
                Path("/tmp/alb"),
                script=Path("/tmp/tagsmith.py"),
                undo_suffix_fn=lambda _p: (),
                out=io.StringIO(),
            )
        self.assertTrue(timeouts)
        self.assertTrue(all(t == td_compound.ITEM_TIMEOUT_S for t in timeouts))

        # run_identify_album defaults to FIND_COVER_TIMEOUT_S (580s) for MusicBrainz/AcoustID.
        import td_identify_dispatch
        import td_identify_http
        import threading

        id_timeouts: list[tuple[float, float]] = []

        def fake_id_capture(
            argv: list[str], *, timeout_s: float = 0.0, stop_grace_s: float = 0.0
        ) -> tuple[int, str]:
            id_timeouts.append((timeout_s, stop_grace_s))
            return (
                0,
                '{"candidates": [], "auto_pick_mbid": null, "degraded_reason": null}',
            )

        with mock.patch.object(
            td_compound, "capture_argv", side_effect=fake_id_capture
        ):
            rc_id = td_identify_dispatch.run_identify_album(
                Path("/tmp/alb"),
                script=Path("/tmp/tagsmith.py"),
                undo_suffix_fn=lambda _p: (),
                out=io.StringIO(),
            )
        self.assertEqual(rc_id, 0)
        self.assertEqual(
            id_timeouts,
            [(td_compound.FIND_COVER_TIMEOUT_S, td_compound.STOP_GRACE_120_S)],
        )

        # wait_for_close honors close_deadline and None get_close_deadline cleanly.
        ev = threading.Event()
        td_identify_http.wait_for_close(
            ev,
            lambda: 0.0,
            timeout_s=3540.0,
            idle_timeout_s=300.0,
            clock=lambda: 5.0,
            get_close_deadline=lambda: 2.0,
        )
        td_identify_http.wait_for_close(
            ev,
            lambda: 0.0,
            timeout_s=3540.0,
            idle_timeout_s=0.0,
            clock=lambda: 5.0,
            get_close_deadline=None,
        )


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
