"""Edge-case and branch-coverage tests for Task 6 Dock identify modules."""

from __future__ import annotations

import io
import json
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

import dock_case  # noqa: E402, F401 - puts dock, tools, and shared libraries on sys.path
import td_identify_dispatch  # noqa: E402 - dock/src inserted above
import td_identify_page  # noqa: E402 - dock/src inserted above
import td_identify_queue  # noqa: E402 - dock/src inserted above
import td_identify_server  # noqa: E402 - dock/src inserted above
import td_sources_codec  # noqa: E402 - dock/src inserted above
import ts_undo_state  # noqa: E402 - on sys.path through dock_case
from dock_case import build_album  # noqa: E402 - in tests/
from ts_errors import ConfigError  # noqa: E402 - on sys.path through dock_case

_MBID = "11111111-1111-1111-1111-111111111111"


class _FakeServer:
    def __init__(self, app: td_identify_server.IdentifyReviewApp) -> None:
        self.app = app

    @property
    def url(self) -> str:
        return "http://127.0.0.1:45555/"

    def start(self) -> None:
        self.app.set_host("127.0.0.1:45555")

    def stop(self) -> None:
        pass


def _post(
    app: td_identify_server.IdentifyReviewApp,
    path: str,
    headers: dict[str, str],
    payload: dict[str, object],
) -> tuple[HTTPStatus, dict[str, object]]:
    resp = app.handle_post(path, headers, json.dumps(payload).encode("utf-8"))
    return resp.status, json.loads(resp.body)


class IdentifyEdgeBranchesTest(unittest.TestCase):
    """Exercise error, malformed-input, and fallback branches across Task 6 modules."""

    def test_identify_dispatch_edges(self) -> None:
        script = Path("/tool/tagsmith.py")
        album = Path("/Music/A/B")
        lib = Path("/Music")
        with self.assertRaises(ValueError):
            td_identify_dispatch.identify_item_argv("bad", album, script=script)
        with self.assertRaises(ValueError):
            td_identify_dispatch.identify_global_argv("bad", lib, script=script)
        self.assertIsNone(
            td_identify_dispatch.resolve_global_argv("edit-rules", lib, script=script)
        )
        self.assertIsNone(
            td_identify_dispatch.resolve_item_argv("run", album, script=script)
        )
        self.assertIsNotNone(
            td_identify_dispatch.resolve_global_argv("sweep", lib, script=script)
        )
        self.assertIsNotNone(
            td_identify_dispatch.resolve_global_argv(
                "health-scan-library", lib, script=script
            )
        )
        self.assertIsNotNone(
            td_identify_dispatch.resolve_item_argv(
                "health-scan-album", album, script=script
            )
        )

        for raw in ("", "{not-json"):
            err_buf = io.StringIO()
            out_buf = io.StringIO()

            def cap(_a: list[str], text: str = raw) -> tuple[int, str]:
                return 0, text

            with mock.patch("sys.stderr", err_buf):
                rc = td_identify_dispatch.run_identify_album(
                    album,
                    script=script,
                    capture_runner=cap,
                    undo_suffix_fn=lambda _p: (("undo tags", 0), ("undo art", 0)),
                    out=out_buf,
                )
            self.assertEqual(rc, 1)
            self.assertIn("invalid JSON", err_buf.getvalue())

    def test_sources_codec_edges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            fresh = root / "fresh.toml"
            td_sources_codec.save_acoustid_api_key(fresh, "k-fresh")
            self.assertEqual(
                fresh.read_text(encoding="utf-8"), 'acoustid_api_key = "k-fresh"\n'
            )

            no_table = root / "no_table.toml"
            no_table.write_bytes(('contact = "a@b.invalid"\n').encode("utf-8"))
            no_table.chmod(0o600)
            td_sources_codec.save_acoustid_api_key(no_table, "k-two")
            self.assertIn(
                'acoustid_api_key = "k-two"', no_table.read_text(encoding="utf-8")
            )

            tight = root / "tight.toml"
            tight.write_bytes(
                ('contact = "a@b.invalid"\n[apple]\nenabled = true\n').encode("utf-8")
            )
            tight.chmod(0o600)
            td_sources_codec.save_acoustid_api_key(tight, "k-three")
            self.assertIn(
                'acoustid_api_key = "k-three"\n\n[apple]',
                tight.read_text(encoding="utf-8"),
            )

            broken = root / "broken.toml"
            broken.write_bytes(("not valid = [\n").encode("utf-8"))
            broken.chmod(0o600)
            with self.assertRaises(ConfigError):
                td_sources_codec.has_acoustid_api_key(
                    broken, {"XDG_CONFIG_HOME": str(root)}
                )
            bad_bytes = root / "bad_bytes.toml"
            bad_bytes.write_bytes(b"\xff\xfe")
            bad_bytes.chmod(0o600)
            with self.assertRaises(ConfigError):
                td_sources_codec.save_acoustid_api_key(bad_bytes, "k-four")

    def test_queue_and_server_error_branches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp).resolve()
            corrupt = lib / "Artist" / "Corrupt"
            build_album(corrupt)
            prop_dir = corrupt / ".tagsmith-identify" / ".proposal"
            prop_dir.mkdir(parents=True)
            (prop_dir / "proposal.json").write_bytes(("{bad json").encode("utf-8"))

            # Single-album corrupt proposal returns error entry.
            single = td_identify_queue.load_initial_queue(
                corrupt, None, "keep_existing"
            )
            self.assertIsNotNone(single[0]["error"])

            # Library mode includes corrupt entry reported by tis_scan.pending_proposals.
            lib_q = td_identify_queue.load_initial_queue(None, lib, "keep_existing")
            self.assertEqual(len(lib_q), 1)
            self.assertIsNotNone(lib_q[0]["error"])

            # Library mode handles load_proposal error and vanished proposal between scan and load.
            good = lib / "Artist" / "Good"
            build_album(good)
            good_prop = good / ".tagsmith-identify" / ".proposal"
            good_prop.mkdir(parents=True)
            (good_prop / "proposal.json").write_bytes(('{"schema": 1}').encode("utf-8"))
            with mock.patch(
                "td_identify_queue.ti_proposal.load_proposal",
                side_effect=ConfigError("boom"),
            ):
                # Force pending_proposals to report no error so the second load_proposal raises.
                fake_pending = mock.MagicMock(album="Artist/Good", error=None)
                with mock.patch(
                    "td_identify_queue.tis_scan.pending_proposals",
                    return_value=(fake_pending,),
                ):
                    errored = td_identify_queue.load_initial_queue(
                        None, lib, "keep_existing"
                    )
                self.assertEqual(errored[0]["error"], "boom")
            fake_pending = mock.MagicMock(album="Artist/Good", error=None)
            with (
                mock.patch(
                    "td_identify_queue.tis_scan.pending_proposals",
                    return_value=(fake_pending,),
                ),
                mock.patch(
                    "td_identify_queue.ti_proposal.load_proposal", return_value=None
                ),
            ):
                self.assertEqual(
                    td_identify_queue.load_initial_queue(None, lib, "keep_existing"), []
                )

            # Soft loaders swallow ConfigError cleanly.
            bad_sources = lib / "sources.toml"
            bad_sources.write_bytes(("bad = [\n").encode("utf-8"))
            bad_sources.chmod(0o600)
            self.assertIsNone(
                td_identify_queue.load_secret_soft(
                    bad_sources, {"XDG_CONFIG_HOME": str(lib)}
                )
            )

            # Server edge branches: non-string mbid, empty album, rules_path on fetch,
            # unknown album on fetch/dismiss, runner errors on fetch/dismiss, library serve.
            rules = lib / "rules.toml"
            rules.write_bytes(("schema = 1\n").encode("utf-8"))
            seen_fetch: list[list[str]] = []

            def fail_runner(argv: list[str]) -> tuple[int, str, str]:
                seen_fetch.append(argv)
                return 2, "", "cli failed"

            app = td_identify_server.IdentifyReviewApp(
                token="t1",
                library=lib,
                rules_path=rules,
                host="127.0.0.1:50009",
                run_identify_fn=fail_runner,
            )
            hdrs = {"Host": "127.0.0.1:50009", "X-CSRF-Token": "t1"}
            self.assertEqual(
                _post(app, "/api/apply", hdrs, {"album": "", "mbid": 123})[0],
                HTTPStatus.BAD_REQUEST,
            )
            self.assertEqual(
                _post(app, "/api/apply", hdrs, {"album": str(corrupt), "mbid": 123})[0],
                HTTPStatus.BAD_REQUEST,
            )
            self.assertEqual(
                _post(
                    app, "/api/fetch-mbid", hdrs, {"album": "missing", "mbid": _MBID}
                )[0],
                HTTPStatus.BAD_REQUEST,
            )
            self.assertEqual(
                _post(
                    app, "/api/fetch-mbid", hdrs, {"album": str(corrupt), "mbid": _MBID}
                )[0],
                HTTPStatus.BAD_REQUEST,
            )
            self.assertIn("--rules", seen_fetch[-1])
            self.assertEqual(
                _post(app, "/api/dismiss", hdrs, {"album": "missing"})[0],
                HTTPStatus.BAD_REQUEST,
            )
            self.assertEqual(
                _post(app, "/api/dismiss", hdrs, {"album": str(corrupt)})[0],
                HTTPStatus.BAD_REQUEST,
            )

            # serve_identify_review in library mode and with empty undo suffix.
            out = io.StringIO()
            created: list[_FakeServer] = []

            def factory(
                review_app: td_identify_server.IdentifyReviewApp,
            ) -> _FakeServer:
                srv = _FakeServer(review_app)
                created.append(srv)
                return srv

            rc = td_identify_server.serve_identify_review(
                library=lib,
                open_browser=lambda _u: created[-1].app.done_event.set(),
                server_factory=factory,
                stream=out,
            )
            self.assertEqual(rc, 0)
            self.assertIn("identify review:", out.getvalue())

            with mock.patch.object(ts_undo_state, "undo_state_suffix", return_value=()):
                rc2 = td_identify_server.serve_identify_review(
                    album=corrupt,
                    open_browser=lambda _u: created[-1].app.done_event.set(),
                    server_factory=factory,
                    stream=io.StringIO(),
                )
            self.assertEqual(rc2, 0)

    def test_fetch_mbid_reload_errors_secret_beside_rules_concurrency_and_manifest(
        self,
    ) -> None:
        import threading
        import dk_manifest
        import dock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "Artist" / "Album"
            build_album(album)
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
            # rules_path beside mode-0600 sources.toml (sources_path omitted).
            rules = root / "rules.toml"
            rules.write_bytes(("schema = 1\n").encode("utf-8"))
            sources = root / "sources.toml"
            sources.write_bytes(
                ('acoustid_api_key = "beside-rules-secret"\n').encode("utf-8")
            )
            sources.chmod(0o600)
            hdrs = {"Host": "127.0.0.1:50010", "X-CSRF-Token": "tok-c"}

            # 1) fetch-mbid load_proposal raises ConfigError -> 500 scrubbed.
            app_err = td_identify_server.IdentifyReviewApp(
                token="tok-c",
                album=album,
                rules_path=rules,
                host="127.0.0.1:50010",
                run_identify_fn=lambda _a: (0, "", ""),
            )
            with mock.patch(
                "td_identify_server.ti_proposal.load_proposal",
                side_effect=ConfigError("bad proposal beside-rules-secret"),
            ):
                st, body = _post(app_err, "/api/fetch-mbid", hdrs, {"mbid": _MBID})
            self.assertEqual(st, HTTPStatus.INTERNAL_SERVER_ERROR)
            self.assertFalse(body["ok"])
            self.assertNotIn("beside-rules-secret", str(body["error"]))
            self.assertIn("[redacted]", str(body["error"]))

            # 2) fetch-mbid load_proposal returns None -> 400 ok=False.
            with mock.patch(
                "td_identify_server.ti_proposal.load_proposal", return_value=None
            ):
                st2, body2 = _post(app_err, "/api/fetch-mbid", hdrs, {"mbid": _MBID})
            self.assertEqual(st2, HTTPStatus.BAD_REQUEST)
            self.assertFalse(body2["ok"])

            # 3) Concurrent POST for same album returns 409 Conflict; single count.
            entered = threading.Event()
            release = threading.Event()

            def gated_runner(_a: list[str]) -> tuple[int, str, str]:
                entered.set()
                release.wait(timeout=5.0)
                return 0, "", ""

            app_race = td_identify_server.IdentifyReviewApp(
                token="tok-c",
                album=album,
                rules_path=rules,
                host="127.0.0.1:50010",
                run_identify_fn=gated_runner,
            )
            first_result: list[tuple[HTTPStatus, dict[str, object]]] = []
            t1 = threading.Thread(
                target=lambda: first_result.append(
                    _post(app_race, "/api/apply", hdrs, {"mbid": _MBID})
                )
            )
            t1.start()
            self.assertTrue(entered.wait(timeout=5.0))
            st_conflict, body_conflict = _post(
                app_race, "/api/dismiss", hdrs, {"album": str(album)}
            )
            self.assertEqual(st_conflict, HTTPStatus.CONFLICT)
            self.assertFalse(body_conflict["ok"])
            release.set()
            t1.join(timeout=5.0)
            self.assertEqual(first_result[0][0], HTTPStatus.OK)
            self.assertEqual(app_race.applied_count, 1)
            self.assertEqual(app_race.dismissed_count, 0)
            # Duplicate removal never double-counts.
            app_race._remove_from_queue(album, applied=True)
            self.assertEqual(app_race.applied_count, 1)

            # 4) Page disables controls while busy and clamps selection after POST.
            html = td_identify_page.render_identify_page("tok")
            for snippet in (
                "let busy = false;",
                "function setBusy(",
                "finally {",
                "clampSelection();",
            ):
                self.assertIn(snippet, html)

            # 5) Existing item summary regexes accept ` · undo identify 1`.
            manifest = dk_manifest.load_manifest(dock.MANIFEST)
            for name, line in (
                (
                    "run",
                    "tags changed 1 · art changed 0 · errors 0 · shrink 0 · square 0 · "
                    "square big 0 · proposed 0 · proposed big 0 · no cover found 0 · "
                    "shared 0 · shared small 0 · shared small unfound 0 · coverless 0 · "
                    "small unfound 0 · undo tags 0 · undo art 0 · undo identify 1 · result Done",
                ),
                (
                    "choose-cover",
                    "changed 0 · unchanged 0 · errors 0 · undo tags 0 · undo art 0 · "
                    "undo identify 1 · previews 1",
                ),
                (
                    "shrink",
                    "changed 1 · unchanged 0 · errors 0 · undo tags 0 · undo art 0 · undo identify 1",
                ),
                (
                    "undo-art",
                    "undone 1 · unchanged 0 · already undone 0 · errors 0 · "
                    "undo tags 0 · undo art 0 · undo identify 1",
                ),
                (
                    "scan-album",
                    "tags dirty 1 · art findings 0 · undo tags 0 · undo art 0 · undo identify 1",
                ),
            ):
                vals = dk_manifest.summary_values(manifest, line, action=name)
                self.assertEqual(vals.get("undo_identify"), "1", f"{name}: {vals}")


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
