"""Tests for dock identify server shutdown, compilation artist, and compound grace."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http import HTTPStatus
from pathlib import Path
from unittest import mock

_TESTS_DIR = Path(__file__).resolve().parent
_DOCK_DIR = _TESTS_DIR.parent
_SRC_DIR = _DOCK_DIR / "src"
for _p in (str(_TESTS_DIR), str(_SRC_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import dock_case  # noqa: E402, F401 - bootstraps dock, tools, and shared libraries
import td_identify_server  # noqa: E402 - follows dock_case bootstrap
import td_compound  # noqa: E402 - follows bootstrap
import td_identify_dispatch  # noqa: E402 - follows bootstrap
import td_identify_http  # noqa: E402 - follows bootstrap
import td_identify_page  # noqa: E402 - follows bootstrap
import td_identify_queue  # noqa: E402 - follows bootstrap
import td_rules_page  # noqa: E402 - follows bootstrap
import td_rules_server  # noqa: E402 - follows bootstrap
import ik_models  # noqa: E402 - follows td_identify_server bootstrap
import ti_proposal  # noqa: E402 - follows td_identify_server bootstrap

_MBID = "11111111-1111-4111-8111-111111111111"
_FRAME = b"\xff\xfb\x90\x00" + bytes(413)


def _make_compilation_album(root: Path) -> tuple[Path, ti_proposal.IdentifyProposal]:
    """Create a 1-track compilation album with a saved identify proposal."""
    album = root / "VA - Sampler"
    album.mkdir(parents=True, exist_ok=True)
    (album / "01.mp3").write_bytes(_FRAME * 4)
    cand = ik_models.ReleaseCandidate(
        mbid=_MBID,
        title="Sampler",
        artist="Various Artists",
        date="2020",
        country="US",
        media_format="CD",
        track_count=1,
        disc_count=1,
        is_compilation=True,
        tracks=(
            ik_models.ReleaseTrack(
                position=1,
                disc_number=1,
                title="Track One",
                artist="Artist One",
                recording_id="22222222-2222-4222-8222-222222222222",
            ),
        ),
        score=0.95,
    )
    probes = (ik_models.TrackProbe(path="01.mp3", track_number=1, disc_number=1),)
    proposal = ti_proposal.IdentifyProposal(
        selected_index=0,
        auto_pick_mbid=None,
        candidates=(cand,),
        probes=probes,
        diffs=(),
    )
    ti_proposal.save_proposal(album, proposal)
    return album, proposal


class TestInFlightAndCloseDeadline(unittest.TestCase):
    """Item 3: block idle/close shutdown while in flight; refresh activity; clear deadline."""

    def test_identify_wait_for_close_waits_while_busy_then_exits(self) -> None:
        done = threading.Event()
        now = [0.0]
        busy = [True]
        ticks = [0]

        def clock() -> float:
            ticks[0] += 1
            if ticks[0] == 1:
                return 0.0
            if ticks[0] == 2:
                # Past idle_timeout_s and close_deadline, but still busy.
                now[0] = 50.0
                return now[0]
            if ticks[0] == 3:
                busy[0] = False
                now[0] = 51.0
                return now[0]
            now[0] = 52.0
            return now[0]

        td_identify_http.wait_for_close(
            done,
            lambda: 0.0,
            timeout_s=100.0,
            idle_timeout_s=10.0,
            clock=clock,
            get_close_deadline=lambda: 5.0,
            is_busy=lambda: busy[0],
        )
        # Must not have exited on tick 2 while busy was True.
        self.assertGreaterEqual(ticks[0], 3)

    def test_identify_wait_for_close_respects_hard_timeout_even_when_busy(self) -> None:
        done = threading.Event()
        calls = [0]

        def clock() -> float:
            calls[0] += 1
            return 0.0 if calls[0] == 1 else 200.0

        td_identify_http.wait_for_close(
            done,
            lambda: 0.0,
            timeout_s=100.0,
            idle_timeout_s=10.0,
            clock=clock,
            is_busy=lambda: True,
        )
        self.assertEqual(calls[0], 2)

    def test_identify_non_close_post_clears_deadline_and_refreshes_activity(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album, _ = _make_compilation_album(root)
            now = [10.0]

            def slow_runner(_argv: list[str]) -> tuple[int, str, str]:
                # Simulate a long operation advancing the clock.
                now[0] = 85.0
                return 0, "", ""

            app = td_identify_server.IdentifyReviewApp(
                token="tok-close",
                album=album,
                host="127.0.0.1:50001",
                run_identify_fn=slow_runner,
                clock=lambda: now[0],
            )
            headers = {
                "Host": "127.0.0.1:50001",
                "Origin": "http://127.0.0.1:50001",
                "X-CSRF-Token": "tok-close",
            }
            # Pagehide beacon sets close_deadline.
            app.handle_post(
                "/api/close",
                headers,
                json.dumps({"token": "tok-close", "reason": "pagehide"}).encode(
                    "utf-8"
                ),
            )
            self.assertIsNotNone(app.close_deadline)

            # Non-close POST clears close_deadline and refreshes last_activity on completion.
            now[0] = 11.0
            res = app.handle_post(
                "/api/dismiss",
                headers,
                json.dumps({"album": str(album)}).encode("utf-8"),
            )
            self.assertEqual(res.status, HTTPStatus.OK)
            self.assertIsNone(app.close_deadline)
            self.assertEqual(app.last_activity, 85.0)
            self.assertFalse(app.has_in_flight())

    def test_rules_server_tracks_in_flight_clears_deadline_and_refreshes_activity(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            rules_path = root / "rules.toml"
            now = [10.0]
            app = td_rules_server.RulesEditorApp(
                rules_path,
                {"XDG_CONFIG_HOME": str(root)},
                "tok-rules",
                host="127.0.0.1:50002",
                clock=lambda: now[0],
            )
            headers = {
                "Host": "127.0.0.1:50002",
                "Origin": "http://127.0.0.1:50002",
                "X-Tagsmith-Token": "tok-rules",
            }
            app.handle_post(
                "/api/close",
                headers,
                json.dumps({"token": "tok-rules", "reason": "pagehide"}).encode(
                    "utf-8"
                ),
            )
            self.assertIsNotNone(app.close_deadline)

            observed_in_flight: list[bool] = []
            real_validate = td_rules_server.td_rules_codec.validate_rules_text

            def slow_validate(text: str) -> object:
                observed_in_flight.append(app.has_in_flight())
                now[0] = 77.0
                return real_validate(text)

            now[0] = 11.0
            with mock.patch.object(
                td_rules_server.td_rules_codec,
                "validate_rules_text",
                side_effect=slow_validate,
            ):
                res = app.handle_post(
                    "/api/validate",
                    headers,
                    json.dumps({"mode": "raw", "toml": "schema = 1\n"}).encode("utf-8"),
                )
            self.assertEqual(res.status, HTTPStatus.OK)
            self.assertTrue(observed_in_flight and all(observed_in_flight))
            self.assertIsNone(app.close_deadline)
            self.assertEqual(app.last_activity, 77.0)
            self.assertFalse(app.has_in_flight())

            # _wait_for_close blocks idle/close shutdown while app.has_in_flight() is True.
            ticks = [0]
            app.last_activity = 0.0
            app.close_deadline = 5.0
            app._in_flight = 1

            def wait_clock() -> float:
                ticks[0] += 1
                if ticks[0] == 1:
                    return 0.0
                if ticks[0] == 2:
                    return 50.0
                app._in_flight = 0
                return 51.0

            td_rules_server._wait_for_close(
                app, timeout_s=100.0, idle_timeout_s=10.0, clock=wait_clock
            )
            self.assertGreaterEqual(ticks[0], 3)

            # Hard timeout still exits even when in_flight > 0.
            app._in_flight = 1
            hard_ticks = [0]

            def hard_clock() -> float:
                hard_ticks[0] += 1
                return 0.0 if hard_ticks[0] == 1 else 200.0

            td_rules_server._wait_for_close(
                app, timeout_s=100.0, idle_timeout_s=10.0, clock=hard_clock
            )
            self.assertEqual(hard_ticks[0], 2)


class TestCompilationArtistForwarding(unittest.TestCase):
    """Item 5: load rules.naming.compilation_artist softly and pass into track diffs."""

    def test_load_compilation_artist_soft_and_diff_preview(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album, _ = _make_compilation_album(root)
            rules_path = root / "rules.toml"
            rules_path.write_bytes(b'schema = 1\n[naming]\ncompilation_artist = "VA"\n')
            self.assertEqual(
                td_identify_queue.load_compilation_artist_soft(rules_path, {}), "VA"
            )

            bad_rules = root / "bad.toml"
            bad_rules.write_bytes(b"not = [valid\n")
            self.assertEqual(
                td_identify_queue.load_compilation_artist_soft(bad_rules, {}),
                "Various Artists",
            )

            app = td_identify_server.IdentifyReviewApp(
                token="tok-va",
                album=album,
                rules_path=rules_path,
                host="127.0.0.1:50003",
                run_identify_fn=lambda _a: (0, "", ""),
            )
            snap = app._snapshot()
            cand_diffs = snap[0]["candidate_diffs"]
            assert isinstance(cand_diffs, list)
            extras = cand_diffs[0][0]["extra_fields"]
            self.assertIn("TPE2: VA", extras)

            # /api/fetch-mbid also uses the configured compilation_artist.
            headers = {
                "Host": "127.0.0.1:50003",
                "Origin": "http://127.0.0.1:50003",
                "X-CSRF-Token": "tok-va",
            }
            res = app.handle_post(
                "/api/fetch-mbid",
                headers,
                json.dumps({"album": str(album), "mbid": _MBID}).encode("utf-8"),
            )
            self.assertEqual(res.status, HTTPStatus.OK)
            body = json.loads(res.body.decode("utf-8"))
            self.assertIn(
                "TPE2: VA", body["proposal"]["candidate_diffs"][0][0]["extra_fields"]
            )


class TestCompoundGraceAndInvalidJson(unittest.TestCase):
    """Items 6, 7, 9: stop_grace_s on capture_argv, find-cover and identify-album JSON."""

    def test_capture_argv_uses_stop_grace_s_on_keyboard_interrupt(self) -> None:
        timeouts_seen: list[float | None] = []

        class FakeProc:
            pid = 99999
            returncode = 0

            def communicate(self, timeout: float | None = None) -> tuple[str, None]:
                timeouts_seen.append(timeout)
                if len(timeouts_seen) == 1:
                    raise KeyboardInterrupt
                return "", None

            def terminate(self) -> None:
                pass

            def kill(self) -> None:
                pass

        with (
            mock.patch.object(subprocess, "Popen", return_value=FakeProc()),
            mock.patch.object(td_compound, "interrupt_process_group"),
            self.assertRaises(KeyboardInterrupt),
        ):
            td_compound.capture_argv(["echo", "hi"], timeout_s=30.0, stop_grace_s=110.0)
        self.assertEqual(timeouts_seen, [30.0, 110.0])

    def test_run_find_cover_invalid_json_logs_stderr_and_returns_1(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = td_compound.run_find_cover(
                Path("/fake/album"),
                script=Path("/fake/tagsmith.py"),
                capture_runner=lambda _argv: (0, "not valid json"),
                undo_suffix_fn=lambda _p: (),
                out=out,
            )
        self.assertEqual(code, 1)
        self.assertIn("find-cover: invalid JSON output", err.getvalue())
        self.assertEqual(out.getvalue(), "")

    def test_run_identify_album_invalid_json_sets_review_zero(self) -> None:
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = td_identify_dispatch.run_identify_album(
                Path("/fake/album"),
                script=Path("/fake/tagsmith.py"),
                capture_runner=lambda _argv: (0, "not valid json"),
                undo_suffix_fn=lambda _p: (),
                out=out,
            )
        self.assertEqual(code, 1)
        self.assertIn("identify-album: invalid JSON output", err.getvalue())
        self.assertIn("review 0", out.getvalue())


class TestPagesAndSurrogateTokens(unittest.TestCase):
    """Items 8 & 11: page UI behaviors and UTF-16 surrogate rejection."""

    def test_identify_and_rules_pages_preserve_selection_and_disable_on_close(
        self,
    ) -> None:
        id_html = td_identify_page.render_identify_page("tok")
        self.assertIn("clampSelection(ok ? null : item.album_path)", id_html)
        self.assertIn("const locked = busy || sessionClosed;", id_html)

        rules_html = td_rules_page.render_editor_html("tok")
        self.assertIn("let rulesLoaded = false;", rules_html)
        self.assertIn("let closedSaveShown = false;", rules_html)
        self.assertIn("rulesLoaded = true;", rules_html)
        self.assertIn("if (busy || sessionClosed || !rulesLoaded) return;", rules_html)
        self.assertIn("setActionsDisabled(true);", rules_html)
        self.assertIn(
            'setControlsDisabled(["btn-close", "btn-add-rif"], false);', rules_html
        )
        self.assertIn(
            "if (!busy && rulesLoaded) setMutationDisabled(false);", rules_html
        )
        self.assertIn("if (sessionClosed) return;", rules_html)
        self.assertIn(
            'if (route === "/api/save") { closedSaveShown = true; '
            'showStatus(CLOSED_MSG + " " + (ok ? okMsg(data) : errPrefix + data.error), ok); }',
            rules_html,
        )
        self.assertIn("if (!closedSaveShown) showStatus(CLOSED_MSG, true);", rules_html)
        self.assertIn("closedSaveShown = false;", rules_html)
        self.assertEqual(
            rules_html.count(
                "if (!sessionClosed && rulesLoaded) setMutationDisabled(false);"
            ),
            2,
        )

    def test_surrogate_tokens_return_false_and_403(self) -> None:
        # JSON \ud800 decodes to a lone UTF-16 surrogate in Python str.
        surrogate_body = b'{"token": "\\ud800"}'
        self.assertFalse(td_identify_http.beacon_token_matches(surrogate_body, "tok"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album, _ = _make_compilation_album(root)
            id_app = td_identify_server.IdentifyReviewApp(
                token="tok-s",
                album=album,
                host="127.0.0.1:50004",
            )
            res_id = id_app.handle_post(
                "/api/close",
                {"Host": "127.0.0.1:50004", "Origin": "http://127.0.0.1:50004"},
                surrogate_body,
            )
            self.assertEqual(res_id.status, HTTPStatus.FORBIDDEN)

            rules_app = td_rules_server.RulesEditorApp(
                root / "rules.toml",
                {"XDG_CONFIG_HOME": str(root)},
                "tok-s",
                host="127.0.0.1:50004",
            )
            res_rules = rules_app.handle_post(
                "/api/close",
                {"Host": "127.0.0.1:50004", "Origin": "http://127.0.0.1:50004"},
                surrogate_body,
            )
            self.assertEqual(res_rules.status, HTTPStatus.FORBIDDEN)
            self.assertFalse(rules_app._token_matches("\ud800"))


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
