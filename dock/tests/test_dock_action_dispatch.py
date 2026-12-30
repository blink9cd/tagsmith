"""Tests for dock identify dispatch, tag refresh, and scan error handling."""

from __future__ import annotations

import contextlib
import io
import json
import signal
import subprocess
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
import td_dispatch  # noqa: E402 - dock/src inserted above
import td_health  # noqa: E402 - dock/src inserted above
import td_identify_dispatch  # noqa: E402 - dock/src inserted above
import td_identify_http  # noqa: E402 - dock/src inserted above
import td_identify_page  # noqa: E402 - dock/src inserted above
import td_identify_server  # noqa: E402 - dock/src inserted above
import td_rules_server  # noqa: E402 - dock/src inserted above
import td_scan  # noqa: E402 - dock/src inserted above
import td_tag_refresh  # noqa: E402 - dock/src inserted above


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


class IdentifyFixesTest(unittest.TestCase):
    """Identify stderr masking, HTTP timeout/OSError, extra_fields, beacon, auto-refresh."""

    def test_run_identify_album_does_not_mask_stderr_on_error(self) -> None:
        out = io.StringIO()
        code = td_identify_dispatch.run_identify_album(
            Path("/tmp/alb"),
            script=Path("/tmp/tagsmith.py"),
            capture_runner=lambda _argv: (2, ""),
            undo_suffix_fn=lambda _p: (),
            out=out,
        )
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")

        ok_out = io.StringIO()
        ok_code = td_identify_dispatch.run_identify_album(
            Path("/tmp/alb"),
            script=Path("/tmp/tagsmith.py"),
            capture_runner=lambda _argv: (
                0,
                json.dumps({"candidates": [{"mbid": "a"}], "auto_pick_mbid": None}),
            ),
            undo_suffix_fn=lambda _p: (),
            out=ok_out,
        )
        self.assertEqual(ok_code, 0)
        self.assertIn("review 1", ok_out.getvalue())

    def test_default_run_identify_catches_timeout_and_oserror(self) -> None:
        fake_done = mock.Mock(returncode=0, stdout="ok", stderr="")
        with mock.patch("bounded_run.run_bounded", return_value=fake_done):
            self.assertEqual(
                td_identify_http.default_run_identify(["x"]), (0, "ok", "")
            )

        with mock.patch(
            "bounded_run.run_bounded",
            side_effect=subprocess.TimeoutExpired(cmd=["x"], timeout=1.0),
        ):
            code, stdout, stderr = td_identify_http.default_run_identify(["x"])
        self.assertEqual(code, 124)
        self.assertEqual(stdout, "")
        self.assertIn("timed out", stderr)

        with mock.patch("bounded_run.run_bounded", side_effect=OSError("boom")):
            code2, stdout2, stderr2 = td_identify_http.default_run_identify(["x"])
        self.assertEqual(code2, 1)
        self.assertEqual(stdout2, "")
        self.assertIn("OSError", stderr2)

    def test_identify_page_renders_extra_fields_and_beacon(self) -> None:
        html_doc = td_identify_page.render_identify_page("csrf-1", nonce="n-1")
        self.assertIn("extra_fields", html_doc)
        self.assertIn("sendBeacon", html_doc)
        self.assertIn("pagehide", html_doc)
        self.assertNotIn("beforeunload", html_doc)

    def test_identify_review_auto_refresh_beacon_and_http_helpers(self) -> None:
        self.assertFalse(td_identify_http.beacon_token_matches(b"", "tok"))
        self.assertFalse(td_identify_http.beacon_token_matches(b"{bad", "tok"))
        self.assertFalse(td_identify_http.beacon_token_matches(b"[]", "tok"))
        self.assertFalse(td_identify_http.beacon_token_matches(b'{"token":1}', "tok"))
        self.assertTrue(
            td_identify_http.beacon_token_matches(b'{"token":"tok"}', "tok")
        )
        self.assertFalse(td_identify_http.is_pagehide_beacon(b""))
        self.assertFalse(td_identify_http.is_pagehide_beacon(b"{bad"))
        self.assertTrue(
            td_identify_http.is_pagehide_beacon(b'{"token":"tok","reason":"pagehide"}')
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            self.assertEqual(td_identify_http.read_changed_lines(root / "nope.txt"), [])
            bad = root / "bad.txt"
            bad.write_bytes(b"\xff\xfe")
            self.assertEqual(td_identify_http.read_changed_lines(bad), [])
            big = root / "big.txt"
            big.write_bytes(b"a" * 16)
            with mock.patch.object(td_tag_refresh, "MAX_CHANGED_LIST_BYTES", 4):
                self.assertEqual(td_identify_http.read_changed_lines(big), [])
                self.assertEqual(
                    td_tag_refresh.run_tag_refresh(
                        big, command_prefix=["tr"], notice=lambda _m: None
                    ),
                    0,
                )
            self.assertEqual(
                td_identify_http.run_post_review_refresh([], lambda _p: 9), 0
            )
            seen_tracks: list[str] = []

            def check_list(path: Path) -> int:
                seen_tracks.extend(path.read_text(encoding="utf-8").splitlines())
                return 0

            self.assertEqual(
                td_identify_http.run_post_review_refresh([" /a/01 .mp3 "], check_list),
                0,
            )
            self.assertEqual(seen_tracks, [" /a/01 .mp3 "])

            album = root / "Artist" / "Album"
            dock_case.build_album(album)
            prop_dir = album / ".tagsmith-identify" / ".proposal"
            prop_dir.mkdir(parents=True)
            (prop_dir / "proposal.json").write_bytes(
                json.dumps(
                    {
                        "schema": 1,
                        "selected_index": 0,
                        "auto_pick_mbid": None,
                        "degraded_reason": None,
                        "candidates": [],
                        "probes": [],
                        "diffs": [],
                    }
                ).encode("utf-8")
            )

            def apply_runner(argv: list[str]) -> tuple[int, str, str]:
                if "--changed-list" in argv:
                    cl = Path(argv[argv.index("--changed-list") + 1])
                    if "--mbid" in argv and "fatal" in argv:
                        return 2, "", "fatal"
                    if "--mbid" in argv and "fail" in argv:
                        atomic_write.replace_text(cl, f"{album / '02.mp3'}\n")
                        return 1, "", "boom"
                    atomic_write.replace_text(cl, f"{album / '01.mp3'}\n")
                return 0, "", ""

            refreshed_lists: list[str] = []

            class _DriveServer:
                def __init__(self, app: td_identify_server.IdentifyReviewApp) -> None:
                    self.app = app
                    self.app.set_host("127.0.0.1:44444")

                @property
                def url(self) -> str:
                    return "http://127.0.0.1:44444/"

                def start(self) -> None:
                    pass

                def stop(self) -> None:
                    pass

            created: list[_DriveServer] = []

            def drive(_url: str) -> None:
                app = created[-1].app
                hdrs = {
                    "Host": "127.0.0.1:44444",
                    "Origin": "http://127.0.0.1:44444",
                    "X-CSRF-Token": app.token,
                }
                app.handle_post("/api/apply", hdrs, b'{"mbid":"fatal"}')
                app.handle_post("/api/apply", hdrs, b'{"mbid":"fail"}')
                app.handle_post("/api/apply", hdrs, b'{"mbid":"ok-mbid"}')
                beacon_hdrs = {
                    "Host": "127.0.0.1:44444",
                    "Origin": "http://127.0.0.1:44444",
                }
                bad_close = app.handle_post("/api/close", beacon_hdrs, b'{"token":"x"}')
                self.assertEqual(bad_close.status, HTTPStatus.FORBIDDEN)
                # Pagehide schedules reload grace; GET / cancels it.
                ph_close = app.handle_post(
                    "/api/close",
                    beacon_hdrs,
                    json.dumps({"token": app.token, "reason": "pagehide"}).encode(
                        "utf-8"
                    ),
                )
                self.assertEqual(ph_close.status, HTTPStatus.OK)
                self.assertFalse(app.done_event.is_set())
                self.assertIsNotNone(app.close_deadline)
                app.handle_get("/", beacon_hdrs)
                self.assertIsNone(app.close_deadline)
                ok_close = app.handle_post(
                    "/api/close",
                    beacon_hdrs,
                    json.dumps({"token": app.token}).encode("utf-8"),
                )
                self.assertEqual(ok_close.status, HTTPStatus.OK)

            def make_server(
                review_app: td_identify_server.IdentifyReviewApp,
            ) -> _DriveServer:
                srv = _DriveServer(review_app)
                created.append(srv)
                return srv

            def record_refreshed(path: Path) -> int:
                refreshed_lists.extend(path.read_text(encoding="utf-8").splitlines())
                return 0

            rc = td_identify_server.serve_identify_review(
                album=album,
                open_browser=drive,
                run_identify_fn=apply_runner,
                server_factory=make_server,
                auto_refresh=True,
                refresh_fn=record_refreshed,
                stream=io.StringIO(),
            )
            self.assertEqual(rc, 0)
            self.assertEqual(
                refreshed_lists, [str(album / "02.mp3"), str(album / "01.mp3")]
            )

            ticks = iter([0.0, 0.0, 0.005, 10.0])
            rc_idle = td_identify_server.serve_identify_review(
                album=album,
                open_browser=lambda _u: None,
                server_factory=_DriveServer,
                stream=io.StringIO(),
                idle_timeout_s=0.01,
                clock=lambda: next(ticks, 10.0),
            )
            self.assertEqual(rc_idle, 0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            app = td_rules_server.RulesEditorApp(
                root / "rules.toml", {}, "tok-r", host="127.0.0.1:44445"
            )
            hdrs = {"Host": "127.0.0.1:44445", "Origin": "http://127.0.0.1:44445"}
            for body in (b"", b"{bad", b"[]", b'{"token":1}'):
                self.assertEqual(
                    app.handle_post("/api/close", hdrs, body).status,
                    HTTPStatus.FORBIDDEN,
                )


class DispatchRefreshScanFixesTest(unittest.TestCase):
    """Dispatch environ/timeout/edit-rules/health-undo-genres, tag_refresh, td_scan."""

    def test_dispatch_forwards_environ_and_checks_edit_rules_explicitly(self) -> None:
        seen_env: list[object] = []

        def fake_refresh(
            changed: Path, *, environ: object = None, **_kw: object
        ) -> int:
            seen_env.append((changed.name, environ))
            return 0

        injected = {"XDG_CONFIG_HOME": "/tmp/custom-xdg-refresh"}
        with mock.patch.object(
            td_tag_refresh, "refresh_if_enabled", side_effect=fake_refresh
        ):
            code = td_dispatch.main(
                [
                    "--dispatch",
                    "undo-tags",
                    "--item",
                    "/tmp/album",
                    "--auto-tag-refresh",
                ],
                runner=lambda _argv: 0,
                environ=injected,
            )
        self.assertEqual(code, 0)
        self.assertEqual(seen_env, [("changed.txt", injected)])
        self.assertLess(td_dispatch._ITEM_TIMEOUT_S, 600.0)

        err = io.StringIO()
        called_editor = False

        def fail_editor(**_kw: object) -> int:
            nonlocal called_editor
            called_editor = True
            return 0

        ns = td_dispatch._parser().parse_args(["--dispatch", "edit-rules"])
        ns.dispatch = "unknown-global-mode"
        with contextlib.redirect_stderr(err):
            rc = td_dispatch._dispatch_global(
                ns,
                auto_refresh=False,
                runner=None,
                capture_runner=None,
                refresh_fn=lambda _p: 0,
                editor_fn=fail_editor,
                identify_review_fn=lambda **_kw: 0,
                environ={},
            )
        self.assertEqual(rc, 2)
        self.assertFalse(called_editor)

    def test_health_undo_genres_album_argv_and_dispatch(self) -> None:
        argv, refresh = td_health.health_item_argv(
            "health-undo-genres-album",
            Path("/tmp/alb"),
            python="py",
            script=Path("/tmp/tagsmith.py"),
        )
        self.assertTrue(refresh)
        self.assertEqual(
            argv,
            [
                "py",
                "/tmp/tagsmith.py",
                "health",
                "--album",
                "/tmp/alb",
                "--mode",
                "undo",
                "--check",
                "genres",
                "--progress-lines",
            ],
        )

    def test_review_identify_forwards_auto_refresh_and_refresh_fn(self) -> None:
        seen: list[dict[str, object]] = []

        def fake_review(**kwargs: object) -> int:
            seen.append(dict(kwargs))
            return 0

        refreshed: list[Path] = []

        def rec_refresh(path: Path) -> int:
            refreshed.append(path)
            return 0

        rc = td_dispatch.main(
            [
                "--dispatch",
                "review-identify",
                "--item",
                "/tmp/alb",
                "--auto-tag-refresh",
            ],
            identify_review_fn=fake_review,
            refresh_fn=rec_refresh,
            environ={},
        )
        self.assertEqual(rc, 0)
        self.assertTrue(seen[0]["auto_refresh"])
        self.assertIsNotNone(seen[0]["refresh_fn"])

        seen.clear()
        rc_lib = td_dispatch.main(
            [
                "--dispatch",
                "review-identify-library",
                "--library",
                "/tmp/lib",
                "--auto-tag-refresh",
            ],
            identify_review_fn=fake_review,
            refresh_fn=rec_refresh,
            environ={},
        )
        self.assertEqual(rc_lib, 0)
        self.assertTrue(seen[0]["auto_refresh"])

        if sys.platform != "win32":
            killed: list[tuple[int, int]] = []
            td_dispatch._active_child_pgid[:] = [4242]
            with mock.patch(
                "os.killpg", side_effect=lambda p, s: killed.append((p, s))
            ):
                td_dispatch._outlive_sigint(signal.SIGINT, None)
            self.assertEqual(killed, [(4242, signal.SIGINT)])
            td_dispatch._active_child_pgid[:] = [4243]
            with mock.patch("os.killpg", side_effect=OSError("gone")):
                td_dispatch._outlive_sigint(signal.SIGINT, None)
            self.assertEqual(td_dispatch._active_child_pgid, [])
            td_dispatch._outlive_sigint(signal.SIGINT, None)

    def test_tag_refresh_refuses_symlink_bad_utf8_and_preserves_spaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            real = root / "real.txt"
            atomic_write.replace_text(real, "/music/01.mp3\n")
            link = root / "link.txt"
            _symlink_or_skip(self, link, real)
            ran: list[list[str]] = []

            def rec_run(argv: list[str]) -> int:
                ran.append(argv)
                return 0

            self.assertEqual(
                td_tag_refresh.run_tag_refresh(
                    link,
                    command_prefix=["tr"],
                    runner=rec_run,
                    notice=lambda _m: None,
                ),
                0,
            )
            self.assertEqual(ran, [])

            bad_utf8 = root / "bad.txt"
            bad_utf8.write_bytes(b"\xff\xfe/music/01.mp3\n")
            self.assertEqual(
                td_tag_refresh.run_tag_refresh(
                    bad_utf8,
                    command_prefix=["tr"],
                    runner=rec_run,
                    notice=lambda _m: None,
                ),
                0,
            )
            self.assertEqual(ran, [])

            spaced = root / "spaced.txt"
            atomic_write.replace_text(spaced, " /music/01 .mp3 \n")
            self.assertEqual(
                td_tag_refresh.run_tag_refresh(
                    spaced,
                    command_prefix=["tr"],
                    runner=rec_run,
                    notice=lambda _m: None,
                ),
                0,
            )
            self.assertEqual(ran, [["tr", "--tracks-from", str(spaced)]])

    def test_undo_track_tags_argv_uses_resolved_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            real_album = root / "real_album"
            real_album.mkdir()
            track = real_album / "01.mp3"
            track.write_bytes(b"")
            alias_album = root / "alias_album"
            _symlink_or_skip(self, alias_album, real_album)
            argv = td_scan.undo_track_tags_argv(
                alias_album,
                alias_album / "01.mp3",
                python="py",
                script=Path("/tmp/tagsmith.py"),
            )
            self.assertEqual(argv[argv.index("--album") + 1], str(real_album))
            self.assertEqual(argv[argv.index("--track") + 1], str(track))


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
