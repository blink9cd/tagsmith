"""Unit and session lifecycle tests for ``td_rules_server`` and ``td_rules_page``."""

from __future__ import annotations

import io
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

import dock_case  # noqa: E402, F401 - puts dock and shared libraries on sys.path
import atomic_write  # noqa: E402 - on sys.path through dock_case
import td_rules_codec  # noqa: E402 - dock/src inserted above
import td_rules_server  # noqa: E402 - dock/src inserted above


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


class _FakeServer:
    """In-process server stand-in so ``run_rules_editor`` is tested without sockets."""

    def __init__(self, app: td_rules_server.RulesEditorApp) -> None:
        self.app = app
        self.started = False
        self.stopped = False

    @property
    def url(self) -> str:
        return "http://127.0.0.1:43210/"

    def start(self) -> None:
        self.app.set_host("127.0.0.1:43210")
        self.started = True

    def stop(self) -> None:
        self.stopped = True


class RulesEditorAppTest(unittest.TestCase):
    """Exercise every GET/POST route, CSRF check, validation, and atomic save."""

    def test_get_and_post_endpoints_validate_and_save_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            rules_path = root / "tagsmith" / "rules.toml"
            app = td_rules_server.RulesEditorApp(
                rules_path,
                {"XDG_CONFIG_HOME": str(root)},
                "tok-123",
                host="127.0.0.1:43210",
            )
            auth = {"X-Tagsmith-Token": "tok-123"}

            # GET / renders HTML containing the embedded CSRF token and CSP nonce.
            home = app.handle_get("/", {"Host": "127.0.0.1:43210"})
            self.assertEqual(home.status, HTTPStatus.OK)
            html = home.body.decode("utf-8")
            self.assertIn("Tagsmith Rules Editor", html)
            self.assertIn('data-tab="naming"', html)
            for input_id in (
                "naming-track-filename",
                "naming-album-folder",
                "naming-artist-folder",
                "naming-disc-folder",
                "naming-compilation-artist",
                "naming-fold-typable",
            ):
                self.assertIn(f'id="{input_id}"', html)
            self.assertIn('name="tagsmith-token" content="tok-123"', html)
            self.assertIn(f'nonce="{app.nonce}"', html)
            self.assertNotIn("unsafe-inline", app.csp)
            self.assertIn(f"'nonce-{app.nonce}'", app.csp)

            # Query string is stripped cleanly on GET /.
            home_q = app.handle_get("/?v=1", {"Host": "127.0.0.1:43210"})
            self.assertEqual(home_q.status, HTTPStatus.OK)

            # Mismatched Host header is rejected on GET and POST (DNS rebinding guard).
            self.assertEqual(
                app.handle_get("/", {"Host": "evil.example:43210"}).status,
                HTTPStatus.FORBIDDEN,
            )
            self.assertEqual(
                app.handle_post(
                    "/api/close", {"Host": "evil.example:43210", **auth}, b"{}"
                ).status,
                HTTPStatus.FORBIDDEN,
            )

            # Mismatched Origin header is rejected on GET /api/rules and POST.
            self.assertEqual(
                app.handle_get(
                    "/api/rules",
                    {"Host": "127.0.0.1:43210", "Origin": "https://evil.example"},
                ).status,
                HTTPStatus.FORBIDDEN,
            )
            self.assertEqual(
                app.handle_post(
                    "/api/validate",
                    {
                        "Host": "127.0.0.1:43210",
                        "Origin": "https://evil.example",
                        **auth,
                    },
                    b"{}",
                ).status,
                HTTPStatus.FORBIDDEN,
            )

            # Matching Host and Origin succeed.
            valid_headers = {
                "Host": "127.0.0.1:43210",
                "Origin": "http://127.0.0.1:43210",
                **auth,
            }

            # GET /api/rules returns defaults when rules.toml does not exist.
            initial = app.handle_get("/api/rules", valid_headers)
            self.assertEqual(initial.status, HTTPStatus.OK)
            data = json.loads(initial.body)
            self.assertEqual(data["path"], str(rules_path))
            self.assertFalse(data["exists"])
            self.assertIsNone(data["error"])

            # GET unknown route returns 404.
            self.assertEqual(
                app.handle_get("/nope", valid_headers).status, HTTPStatus.NOT_FOUND
            )

            # POST without CSRF token (with another header present) is forbidden.
            no_csrf = app.handle_post(
                "/api/save",
                {"Host": "127.0.0.1:43210", "Content-Type": "application/json"},
                b"{}",
            )
            self.assertEqual(no_csrf.status, HTTPStatus.FORBIDDEN)

            # POST unknown route returns 404.
            self.assertEqual(
                app.handle_post("/api/unknown", valid_headers, b"{}").status,
                HTTPStatus.NOT_FOUND,
            )

            # Oversized body returns 413.
            big = app.handle_post(
                "/api/validate",
                valid_headers,
                b"x" * (td_rules_server.MAX_BODY_BYTES + 1),
            )
            self.assertEqual(big.status, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)

            # Invalid JSON and non-object JSON return 400.
            self.assertEqual(
                app.handle_post("/api/validate", valid_headers, b"{bad").status,
                HTTPStatus.BAD_REQUEST,
            )
            self.assertEqual(
                app.handle_post("/api/validate", valid_headers, b"[]").status,
                HTTPStatus.BAD_REQUEST,
            )

            # Bad mode, bad raw type, bad form state type return 400.
            for bad_payload in (
                {"mode": "other"},
                {"mode": "raw", "toml": 123},
                {"mode": "form", "state": "nope"},
                {"mode": "raw", "toml": 'schema = 1\n[fields]\nremove = ["TIT2"]\n'},
            ):
                resp = app.handle_post(
                    "/api/validate",
                    valid_headers,
                    json.dumps(bad_payload).encode("utf-8"),
                )
                self.assertEqual(resp.status, HTTPStatus.BAD_REQUEST)
                self.assertFalse(json.loads(resp.body)["ok"])

            # Valid raw validate returns normalized state for tab sync without writing disk.
            ok_val = app.handle_post(
                "/api/validate",
                valid_headers,
                json.dumps({"mode": "raw", "toml": "schema = 1\n"}).encode("utf-8"),
            )
            self.assertEqual(ok_val.status, HTTPStatus.OK)
            self.assertIn("state", json.loads(ok_val.body))
            self.assertFalse(rules_path.exists())

            # Valid form save writes atomically and returns normalized state.
            state = td_rules_codec.rules_state_from_text(None)
            state["fields"] = {"keep": ["TCOM"], "remove": ["TENC"], "remove_if": []}
            ok_save = app.handle_post(
                "/api/save",
                valid_headers,
                json.dumps({"mode": "form", "state": state}).encode("utf-8"),
            )
            self.assertEqual(ok_save.status, HTTPStatus.OK)
            self.assertIn("state", json.loads(ok_save.body))
            self.assertTrue(app.saved)
            self.assertIn('remove = ["TENC"]', rules_path.read_text(encoding="utf-8"))

            # GET /api/rules now sees existing file.
            after = app.handle_get("/api/rules", valid_headers)
            self.assertEqual(after.status, HTTPStatus.OK)
            self.assertTrue(json.loads(after.body)["exists"])

            # Corrupted rules file on disk loads raw text + error for in-place repair.
            atomic_write.replace_text(rules_path, "schema = 999\n")
            corrupted = app.handle_get("/api/rules", valid_headers)
            self.assertEqual(corrupted.status, HTTPStatus.OK)
            corrupted_data = json.loads(corrupted.body)
            self.assertTrue(corrupted_data["exists"])
            self.assertEqual(corrupted_data["toml"], "schema = 999\n")
            self.assertIsNotNone(corrupted_data["error"])

            # Symlink rules file on disk returns 400 from GET /api/rules.
            link_path = root / "link.toml"
            _symlink_or_skip(self, link_path, root / "missing.toml")
            link_app = td_rules_server.RulesEditorApp(
                link_path,
                {"XDG_CONFIG_HOME": str(root)},
                "tok-123",
                host="127.0.0.1:43210",
            )
            self.assertEqual(
                link_app.handle_get("/api/rules", valid_headers).status,
                HTTPStatus.BAD_REQUEST,
            )

            # POST /api/close sets done_event.
            closed = app.handle_post("/api/close", valid_headers, b"{}")
            self.assertEqual(closed.status, HTTPStatus.OK)
            self.assertTrue(app.done_event.is_set())

    def test_run_rules_editor_emits_saved_and_unchanged_summary_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            rules_path = root / "rules.toml"

            # Unchanged session
            out1 = io.StringIO()
            created: list[_FakeServer] = []

            def factory(app: td_rules_server.RulesEditorApp) -> _FakeServer:
                srv = _FakeServer(app)
                created.append(srv)
                return srv

            def close_immediately(_url: str) -> None:
                created[-1].app.done_event.set()

            code1 = td_rules_server.run_rules_editor(
                rules_path=rules_path,
                environ={"XDG_CONFIG_HOME": str(root)},
                open_browser=close_immediately,
                server_factory=factory,
                stream=out1,
            )
            self.assertEqual(code1, 0)
            self.assertTrue(created[-1].started and created[-1].stopped)
            self.assertIn(f"rules: unchanged · {rules_path}", out1.getvalue())

            # Saved session
            out2 = io.StringIO()

            def save_and_close(_url: str) -> None:
                app = created[-1].app
                app.handle_post(
                    "/api/save",
                    {
                        "Host": "127.0.0.1:43210",
                        "Origin": "http://127.0.0.1:43210",
                        "x-tagsmith-token": app.token,
                    },
                    json.dumps({"mode": "raw", "toml": "schema = 1\n"}).encode("utf-8"),
                )
                app.done_event.set()

            code2 = td_rules_server.run_rules_editor(
                rules_path=rules_path,
                environ={"XDG_CONFIG_HOME": str(root)},
                open_browser=save_and_close,
                server_factory=factory,
                stream=out2,
            )
            self.assertEqual(code2, 0)
            self.assertIn(f"rules: saved · {rules_path}", out2.getvalue())


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
