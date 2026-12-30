"""Tests for ``td_identify_server`` and ``td_identify_page``."""

from __future__ import annotations

import http.client
import io
import json
import sys
import tempfile
import unittest
from http import HTTPStatus
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_DOCK_DIR = _HERE.parent
_SRC_DIR = _DOCK_DIR / "src"
for _entry in (str(_HERE), str(_SRC_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import dock_case  # noqa: E402, F401 - puts dock, tools, and shared libraries on sys.path
import ik_models  # noqa: E402 - on sys.path once dock/identify loaded
import td_identify_server  # noqa: E402 - dock/src inserted above
import ti_proposal  # noqa: E402 - identify/src on sys.path through dock_case
from dock_case import build_album  # noqa: E402 - in tests/

_MBID_A1 = "11111111-1111-1111-1111-111111111111"
_MBID_A2 = "22222222-2222-2222-2222-222222222222"
_MBID_B1 = "33333333-3333-3333-3333-333333333333"
_MBID_FETCH = "44444444-4444-4444-4444-444444444444"


def _cand(
    mbid: str,
    title: str,
    artist: str,
    *,
    score: float,
    tracks: tuple[str, ...] = ("One", "Two"),
    reasons: tuple[str, ...] = ("title match", "duration match"),
) -> ik_models.ReleaseCandidate:
    items = tuple(
        ik_models.ReleaseTrack(
            position=idx,
            disc_number=1,
            title=name,
            artist=artist,
            recording_id=f"{mbid[:-1]}{idx}",
        )
        for idx, name in enumerate(tracks, 1)
    )
    return ik_models.ReleaseCandidate(
        mbid=mbid,
        title=title,
        artist=artist,
        date="2020-01-01",
        country="US",
        media_format="CD",
        status="Official",
        track_count=len(items),
        disc_count=1,
        tracks=items,
        score=score,
        reasons=reasons,
    )


def _seed(
    album: Path,
    candidates: tuple[ik_models.ReleaseCandidate, ...],
    *,
    selected_index: int = 0,
    auto_pick_mbid: str | None = None,
    degraded_reason: str | None = None,
) -> None:
    if not album.exists():
        build_album(album)
    probes = tuple(ti_proposal.probe_mp3_album(album))
    pick = (
        next((c for c in candidates if c.mbid == auto_pick_mbid), None)
        if auto_pick_mbid is not None
        else None
    )
    result = ik_models.IdentifyResult(
        probes=probes,
        candidates=candidates,
        auto_pick=pick,
        degraded_reason=degraded_reason,
    )
    ti_proposal.save_proposal(
        album, ti_proposal.build_proposal(album, result, selected_index=selected_index)
    )


class _FakeServer:
    def __init__(self, app: td_identify_server.IdentifyReviewApp) -> None:
        self.app, self.started, self.stopped = app, False, False

    @property
    def url(self) -> str:
        return "http://127.0.0.1:44444/"

    def start(self) -> None:
        self.app.set_host("127.0.0.1:44444")
        self.started = True

    def stop(self) -> None:
        self.stopped = True


def _post(
    app: td_identify_server.IdentifyReviewApp,
    path: str,
    headers: dict[str, str],
    payload: dict[str, Any],
) -> tuple[HTTPStatus, dict[str, Any]]:
    resp = app.handle_post(path, headers, json.dumps(payload).encode("utf-8"))
    return resp.status, json.loads(resp.body)


class IdentifyServerSecurityTest(unittest.TestCase):
    """Verify loopback Host, Origin, and ``X-CSRF-Token`` enforcement."""

    def test_identify_server_rejects_bad_csrf_token(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "Artist" / "Album"
            _seed(
                album,
                (_cand(_MBID_A1, "Alpha", "Artist", score=0.92),),
                auto_pick_mbid=_MBID_A1,
            )
            calls: list[list[str]] = []

            def runner(argv: list[str]) -> tuple[int, str, str]:
                calls.append(argv)
                return 0, "", ""

            app = td_identify_server.IdentifyReviewApp(
                token="session-csrf-xyz",
                library=root,
                host="127.0.0.1:51234",
                run_identify_fn=runner,
            )
            routes: tuple[tuple[str, dict[str, Any]], ...] = (
                ("/api/apply", {"album": str(album), "candidate_index": 0}),
                ("/api/fetch-mbid", {"album": str(album), "mbid": _MBID_FETCH}),
                ("/api/dismiss", {"album": str(album)}),
                ("/api/close", {}),
            )
            header_cases = (
                ("missing-csrf", {"Host": "127.0.0.1:51234"}),
                (
                    "wrong-csrf",
                    {"Host": "127.0.0.1:51234", "X-CSRF-Token": "wrong-token"},
                ),
                (
                    "non-loopback-host",
                    {"Host": "evil.example:51234", "X-CSRF-Token": "session-csrf-xyz"},
                ),
                (
                    "bad-origin",
                    {
                        "Host": "127.0.0.1:51234",
                        "Origin": "https://evil.example",
                        "X-CSRF-Token": "session-csrf-xyz",
                    },
                ),
            )
            for route, payload in routes:
                for label, headers in header_cases:
                    with self.subTest(route=route, case=label):
                        status, body = _post(app, route, headers, payload)
                        self.assertEqual(status, HTTPStatus.FORBIDDEN)
                        self.assertFalse(body["ok"])
            self.assertEqual(calls, [])
            self.assertFalse(app.done_event.is_set())
            self.assertEqual(
                app.handle_get("/", {"Host": "evil.example:51234"}).status,
                HTTPStatus.FORBIDDEN,
            )
            self.assertEqual(
                app.handle_get(
                    "/api/queue",
                    {"Host": "127.0.0.1:51234", "Origin": "https://evil.example"},
                ).status,
                HTTPStatus.FORBIDDEN,
            )

    def test_live_loopback_server_binds_127_0_0_1_and_enforces_csrf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "Single Album"
            _seed(album, (_cand(_MBID_A1, "Solo", "Singer", score=0.88),))
            results: list[int] = []
            out = io.StringIO()

            def probe_and_close(url: str) -> None:
                host, port_s = url.removeprefix("http://").rstrip("/").split(":", 1)
                self.assertEqual(host, "127.0.0.1")
                conn = http.client.HTTPConnection(host, int(port_s), timeout=5)
                try:
                    conn.request("GET", "/")
                    home = conn.getresponse()
                    html = home.read().decode("utf-8")
                    self.assertEqual(home.status, 200)
                    token = html.split('name="tagsmith-csrf" content="', 1)[1].split(
                        '"', 1
                    )[0]
                    conn.request("POST", "/api/close", body=b"{}")
                    bad = conn.getresponse()
                    bad.read()
                    results.append(bad.status)
                    conn.request(
                        "POST",
                        "/api/close",
                        body=b"{}",
                        headers={"X-CSRF-Token": token},
                    )
                    good = conn.getresponse()
                    good.read()
                    results.append(good.status)
                finally:
                    conn.close()

            code = td_identify_server.serve_identify_review(
                album=album, open_browser=probe_and_close, stream=out
            )
            self.assertEqual(code, 0)
            self.assertEqual(results, [403, 200])
            self.assertIn(
                "identify review: applied 0 · dismissed 0 · remaining 1", out.getvalue()
            )


class IdentifyServerWorkflowTest(unittest.TestCase):
    """Verify queue listing, candidate switching, apply, fetch-mbid, and dismiss."""

    def test_identify_server_lists_queue_switches_candidate_and_applies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp).resolve()
            album1, album2 = (
                lib / "Artist A" / "Album One",
                lib / "Artist B" / "Album Two",
            )
            _seed(
                album1,
                (
                    _cand(_MBID_A1, "Edition One", "Artist A", score=0.91),
                    _cand(
                        _MBID_A2,
                        "Edition Two",
                        "Artist A",
                        score=0.87,
                        tracks=("Alt One", "Alt Two"),
                    ),
                ),
                selected_index=0,
                degraded_reason="fpcalc unavailable",
            )
            _seed(
                album2,
                (_cand(_MBID_B1, "Second Album", "Artist B", score=0.96),),
                auto_pick_mbid=_MBID_B1,
            )
            calls: list[list[str]] = []

            def runner(argv: list[str]) -> tuple[int, str, str]:
                calls.append(argv)
                return 0, "changed 2 · unchanged 0 · errors 0\n", ""

            app = td_identify_server.IdentifyReviewApp(
                token="tok-ok",
                library=lib,
                rules_path=lib / "rules.toml",
                host="127.0.0.1:50000",
                run_identify_fn=runner,
            )
            headers = {
                "Host": "127.0.0.1:50000",
                "Origin": "http://127.0.0.1:50000",
                "X-CSRF-Token": "tok-ok",
            }
            home = app.handle_get("/", headers)
            self.assertEqual(home.status, HTTPStatus.OK)
            self.assertIn("Tagsmith Identify Review", home.body.decode("utf-8"))
            self.assertNotIn("unsafe-inline", app.csp)

            items = json.loads(app.handle_get("/api/queue", headers).body)["queue"]
            self.assertEqual(len(items), 2)
            self.assertEqual(items[0]["album"], "Artist A/Album One")
            self.assertEqual(items[0]["selected_index"], 0)
            self.assertEqual(items[0]["degraded_reason"], "fpcalc unavailable")
            self.assertEqual(
                items[0]["candidate_diffs"][1][0]["title_after"], "Alt One"
            )
            self.assertEqual(items[1]["auto_pick_mbid"], _MBID_B1)

            status, applied = _post(
                app, "/api/apply", headers, {"album": str(album1), "candidate_index": 1}
            )
            self.assertEqual(status, HTTPStatus.OK)
            argv = calls[0]
            self.assertIn("identify", argv)
            self.assertIn("apply", argv)
            self.assertIn(str(album1), argv)
            self.assertEqual(argv[argv.index("--candidate") + 1], "1")
            self.assertIn("--rules", argv)
            self.assertEqual(
                [item["album"] for item in applied["queue"]], ["Artist B/Album Two"]
            )
            self.assertEqual(app.applied_count, 1)

    def test_identify_server_fetch_mbid_and_dismiss(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp).resolve()
            album = lib / "Artist" / "Album"
            _seed(album, (_cand(_MBID_A1, "Initial", "Artist", score=0.70),))
            calls: list[list[str]] = []

            def runner(argv: list[str]) -> tuple[int, str, str]:
                calls.append(argv)
                if "--mbid" in argv:
                    _seed(
                        album,
                        (_cand(_MBID_FETCH, "Fetched Release", "Artist", score=0.99),),
                        auto_pick_mbid=_MBID_FETCH,
                    )
                return 0, "", ""

            sources = lib / "sources.toml"
            sources.write_bytes(
                ('acoustid_api_key = "secret-key-val"\n').encode("utf-8")
            )
            sources.chmod(0o600)
            app = td_identify_server.IdentifyReviewApp(
                token="tok-2",
                library=lib,
                sources_path=sources,
                host="127.0.0.1:50001",
                run_identify_fn=runner,
            )
            headers = {"Host": "127.0.0.1:50001", "X-CSRF-Token": "tok-2"}
            status, fetched = _post(
                app,
                "/api/fetch-mbid",
                headers,
                {"album": str(album), "mbid": _MBID_FETCH},
            )
            self.assertEqual(status, HTTPStatus.OK)
            self.assertEqual(calls[0][calls[0].index("--mbid") + 1], _MBID_FETCH)
            self.assertIn("--sources", calls[0])
            self.assertEqual(
                fetched["proposal"]["candidates"][0]["title"], "Fetched Release"
            )
            self.assertEqual(fetched["proposal"]["auto_pick_mbid"], _MBID_FETCH)

            status, dismissed = _post(
                app, "/api/dismiss", headers, {"album": str(album)}
            )
            self.assertEqual(status, HTTPStatus.OK)
            self.assertIn("--dismiss", calls[1])
            self.assertEqual(dismissed["queue"], [])
            self.assertEqual(app.dismissed_count, 1)

    def test_identify_server_validation_and_error_edges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "Solo"
            build_album(album)
            with self.assertRaises(ValueError):
                td_identify_server.IdentifyReviewApp(token="t")
            with self.assertRaises(ValueError):
                td_identify_server.IdentifyReviewApp(
                    token="t", album=album, library=root
                )

            headers = {"Host": "127.0.0.1:50002", "X-CSRF-Token": "tok"}
            empty_app = td_identify_server.IdentifyReviewApp(
                token="tok",
                album=album,
                host="127.0.0.1:50002",
                run_identify_fn=lambda _a: (0, "", ""),
            )
            self.assertEqual(
                json.loads(empty_app.handle_get("/api/queue", headers).body)["queue"],
                [],
            )
            self.assertEqual(
                empty_app.handle_get("/missing", headers).status, HTTPStatus.NOT_FOUND
            )
            self.assertEqual(
                empty_app.handle_post("/api/missing", headers, b"{}").status,
                HTTPStatus.NOT_FOUND,
            )
            self.assertEqual(
                empty_app.handle_post(
                    "/api/apply",
                    headers,
                    b"x" * (td_identify_server.MAX_BODY_BYTES + 1),
                ).status,
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            )
            self.assertEqual(
                empty_app.handle_post("/api/apply", headers, b"{bad").status,
                HTTPStatus.BAD_REQUEST,
            )
            self.assertEqual(
                empty_app.handle_post("/api/apply", headers, b"[]").status,
                HTTPStatus.BAD_REQUEST,
            )

            _seed(album, (_cand(_MBID_A1, "Orig", "Artist", score=0.90),))
            sources = root / "sources.toml"
            sources.write_bytes(
                ('acoustid_api_key = "super-secret-abc"\n').encode("utf-8")
            )
            sources.chmod(0o600)
            seen: list[list[str]] = []

            def fail_runner(argv: list[str]) -> tuple[int, str, str]:
                seen.append(argv)
                return 1, "", "boom super-secret-abc"

            app = td_identify_server.IdentifyReviewApp(
                token="tok",
                album=album,
                sources_path=sources,
                host="127.0.0.1:50002",
                run_identify_fn=fail_runner,
            )
            for bad in (
                {"album": str(root / "other"), "candidate_index": 0},
                {"candidate_index": True},
                {"candidate_index": -1},
                {},
                {"candidate_index": 0, "mbid": _MBID_A1},
                {"mbid": "   "},
            ):
                self.assertEqual(
                    _post(app, "/api/apply", headers, bad)[0],
                    HTTPStatus.BAD_REQUEST,
                    bad,
                )
            for bad_fetch in ({"mbid": ""}, {"mbid": "--bad-flag"}):
                self.assertEqual(
                    _post(app, "/api/fetch-mbid", headers, bad_fetch)[0],
                    HTTPStatus.BAD_REQUEST,
                )

            status, failed = _post(app, "/api/apply", headers, {"mbid": _MBID_A1})
            self.assertEqual(status, HTTPStatus.BAD_REQUEST)
            self.assertNotIn("super-secret-abc", failed["error"])
            self.assertIn("[redacted]", failed["error"])
            self.assertEqual(len(failed["queue"]), 1)
            self.assertIn("--mbid", seen[-1])

            out = io.StringIO()
            created: list[_FakeServer] = []

            def factory(
                review_app: td_identify_server.IdentifyReviewApp,
            ) -> _FakeServer:
                srv = _FakeServer(review_app)
                created.append(srv)
                return srv

            code = td_identify_server.serve_identify_review(
                album=album,
                open_browser=lambda _u: created[-1].app.done_event.set(),
                server_factory=factory,
                run_identify_fn=lambda _a: (0, "", ""),
                stream=out,
            )
            self.assertEqual(code, 0)
            self.assertTrue(created[-1].started and created[-1].stopped)
            self.assertIn("identify review:", out.getvalue())


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
