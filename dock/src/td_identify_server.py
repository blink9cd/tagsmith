"""Loopback HTTP server for reviewing TagSmith identification proposals.

Mirrors ``td_rules_server``: binds strictly to ``127.0.0.1:0``, enforces loopback ``Host``
and optional ``Origin`` checks, generates a random per-session CSRF token, and rejects any
POST missing or mismatching ``X-CSRF-Token`` (or non-loopback ``Host``) with HTTP ``403``.
"""

from __future__ import annotations

import os
import secrets
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from http import HTTPStatus
from pathlib import Path
from typing import Final, TextIO

_PROJECT_DIR = Path(__file__).resolve().parents[2]
for _entry in (
    str(_PROJECT_DIR / "tagsmith_project"),
    str(_PROJECT_DIR / "album" / "src"),
    str(_PROJECT_DIR / "identify" / "src"),
    str(_PROJECT_DIR / "identify_sweep" / "src"),
):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import tagsmith_project  # noqa: E402 - follows sys.path bootstrap

tagsmith_project.add_shared_libraries(exit_on_failure=False)

import td_activity  # noqa: E402 - follows bootstrap
import td_identify_http  # noqa: E402 - follows bootstrap
import td_identify_page  # noqa: E402 - follows bootstrap
import td_identify_queue  # noqa: E402 - follows bootstrap
import ti_config  # noqa: E402 - follows bootstrap
import ti_proposal  # noqa: E402 - follows bootstrap
import ts_inflate  # noqa: E402 - follows bootstrap
from td_identify_http import (  # noqa: E402 - re-export for callers/tests
    DEFAULT_IDLE_TIMEOUT_S as DEFAULT_IDLE_TIMEOUT_S,
    IDENTIFY_TIMEOUT_S as IDENTIFY_TIMEOUT_S,
    MAX_BODY_BYTES as MAX_BODY_BYTES,
    ReviewResponse as ReviewResponse,
    default_run_identify as _default_run_identify,
    header_value as _header_value,
    json_response as _json_response,
    valid_mbid as _valid_mbid,
)
from ts_errors import ConfigError  # noqa: E402 - follows bootstrap

ts_inflate.install()

#: Path to TagSmith's main CLI dispatcher.
TAGSMITH_SCRIPT: Final = _PROJECT_DIR / "tagsmith.py"
#: Header carrying the per-session CSRF token on all POST endpoints.
CSRF_HEADER: Final = "X-CSRF-Token"
#: Runner returning ``(returncode, stdout, stderr)`` for one ``tagsmith.py`` command.
IdentifyRunner = Callable[[list[str]], tuple[int, str, str]]


def _err(status: HTTPStatus, msg: str) -> ReviewResponse:
    return _json_response(status, {"ok": False, "error": msg})


class IdentifyReviewApp(td_activity.ActivityMixin):
    """Stateful HTTP dispatcher for one TagSmith identify proposal-review session."""

    def __init__(
        self,
        *,
        token: str,
        album: Path | None = None,
        library: Path | None = None,
        rules_path: Path | None = None,
        sources_path: Path | None = None,
        environ: Mapping[str, str] | None = None,
        run_identify_fn: IdentifyRunner | None = None,
        auto_refresh: bool = False,
        nonce: str = "",
        host: str = "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Initialize one review session for exactly one of *album* or *library*."""
        if (album is None) == (library is None):
            raise ValueError("specify exactly one of album or library")
        self.token = token
        self.album = album.resolve() if album is not None else None
        self.library = library.resolve() if library is not None else None
        self.rules_path = rules_path
        self.sources_path = sources_path
        self.environ = os.environ if environ is None else environ
        self._run = (
            _default_run_identify if run_identify_fn is None else run_identify_fn
        )
        self.auto_refresh = auto_refresh
        self.nonce = nonce or secrets.token_urlsafe(18)
        self.host = host
        self._clock = clock
        self._last_activity = clock()
        self._close_deadline: float | None = None
        self.done_event = threading.Event()
        self.applied_count = 0
        self.dismissed_count = 0
        self.changed_tracks: list[str] = []
        self._lock = threading.Lock()
        self._in_flight: set[str] = set()
        self._settings = td_identify_queue.load_settings_soft(rules_path, self.environ)
        self._compilation_artist = td_identify_queue.load_compilation_artist_soft(
            rules_path, self.environ
        )
        chosen_sources = ti_config.chosen_sources_path(sources_path, rules_path)
        self._secret = td_identify_queue.load_secret_soft(chosen_sources, self.environ)
        self._queue = td_identify_queue.load_initial_queue(
            self.album,
            self.library,
            self._settings.genre_policy,
            write_musicbrainz_ids=self._settings.write_musicbrainz_ids,
            compilation_artist=self._compilation_artist,
        )

    def set_host(self, host: str) -> None:
        """Record the bound ``127.0.0.1:<port>`` authority for Host/Origin checks."""
        self.host = host

    @property
    def remaining_count(self) -> int:
        """Return the number of pending proposals remaining in this session."""
        with self._lock:
            return len(self._queue)

    @property
    def csp(self) -> str:
        """Return the strict per-session Content-Security-Policy header."""
        return (
            f"default-src 'none'; script-src 'nonce-{self.nonce}'; "
            f"style-src 'nonce-{self.nonce}'; connect-src 'self'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )

    def _scrub(self, text: str) -> str:
        return text.replace(self._secret, "[redacted]") if self._secret else text

    def _snapshot(self) -> list[dict[str, object]]:
        with self._lock:
            return list(self._queue)

    def _resolve_target(self, raw_album: object) -> dict[str, object] | None:
        with self._lock:
            if raw_album is None and self.album is not None:
                return next(
                    (e for e in self._queue if e["album_path"] == str(self.album)), None
                )
            if not isinstance(raw_album, str) or not raw_album.strip():
                return None
            target = raw_album.strip()
            return next(
                (e for e in self._queue if target in (e["album_path"], e["album"])),
                None,
            )

    def _base_argv(self, mode: str, album_dir: Path) -> list[str]:
        return [
            sys.executable,
            str(TAGSMITH_SCRIPT),
            "identify",
            "--mode",
            mode,
            "--album",
            str(album_dir),
        ]

    def _run_failed(self, code: int, stdout: str, stderr: str) -> ReviewResponse:
        msg = self._scrub((stderr or stdout or f"exit {code}").strip())
        return _json_response(
            HTTPStatus.BAD_REQUEST,
            {"ok": False, "error": msg, "exit_code": code, "queue": self._snapshot()},
        )

    def _remove_from_queue(self, album_dir: Path, *, applied: bool) -> None:
        target = str(album_dir)
        with self._lock:
            remaining = [item for item in self._queue if item["album_path"] != target]
            removed = len(remaining) < len(self._queue)
            self._queue = remaining
            if removed:
                self.applied_count += int(applied)
                self.dismissed_count += int(not applied)

    def has_in_flight(self) -> bool:
        """Return True while any album operation is actively running."""
        with self._lock:
            return bool(self._in_flight)

    def _run_album_op(
        self, album_dir: Path, op: Callable[[], ReviewResponse]
    ) -> ReviewResponse:
        key = str(album_dir)
        with self._lock:
            if key in self._in_flight:
                return _json_response(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "error": "operation already in progress for album"},
                )
            self._in_flight.add(key)
        try:
            return op()
        finally:
            with self._lock:
                self._in_flight.discard(key)
                self._last_activity = self._clock()

    def _target_or_error(
        self, payload: Mapping[str, object]
    ) -> tuple[dict[str, object], Path] | ReviewResponse:
        entry = self._resolve_target(payload.get("album"))
        if entry is None:
            return _err(HTTPStatus.BAD_REQUEST, "album not in queue")
        return entry, Path(str(entry["album_path"]))

    def _handle_apply(self, payload: Mapping[str, object]) -> ReviewResponse:
        target = self._target_or_error(payload)
        if isinstance(target, ReviewResponse):
            return target
        entry, album_dir = target
        cand_idx, mbid = payload.get("candidate_index"), payload.get("mbid")
        if (cand_idx is None) == (mbid is None):
            return _err(
                HTTPStatus.BAD_REQUEST, "provide exactly one of candidate_index or mbid"
            )
        argv = self._base_argv("apply", album_dir)
        if self.rules_path is not None:
            argv.extend(["--rules", str(self.rules_path)])
        if cand_idx is not None:
            if (
                isinstance(cand_idx, bool)
                or not isinstance(cand_idx, int)
                or cand_idx < 0
            ):
                return _err(
                    HTTPStatus.BAD_REQUEST,
                    "candidate_index must be a non-negative integer",
                )
            argv.extend(["--candidate", str(cand_idx)])
        else:
            cleaned = _valid_mbid(mbid)
            if cleaned is None:
                return _err(HTTPStatus.BAD_REQUEST, "mbid must be a non-empty string")
            argv.extend(["--mbid", cleaned])

        def _execute() -> ReviewResponse:
            if not self.auto_refresh:
                code, stdout, stderr = self._run(argv)
            else:
                with tempfile.TemporaryDirectory(prefix="tagsmith-id-apply-") as tmp:
                    changed_list = Path(tmp) / "changed.txt"
                    code, stdout, stderr = self._run(
                        [*argv, "--changed-list", str(changed_list)]
                    )
                    if code in (0, 1):
                        added = td_identify_http.read_changed_lines(changed_list)
                        with self._lock:
                            self.changed_tracks.extend(added)
            if code != 0:
                return self._run_failed(code, stdout, stderr)
            self._remove_from_queue(album_dir, applied=True)
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "album": str(entry["album"]),
                    "exit_code": code,
                    "queue": self._snapshot(),
                },
            )

        return self._run_album_op(album_dir, _execute)

    def _handle_fetch_mbid(self, payload: Mapping[str, object]) -> ReviewResponse:
        target = self._target_or_error(payload)
        if isinstance(target, ReviewResponse):
            return target
        entry, album_dir = target
        cleaned = _valid_mbid(payload.get("mbid"))
        if cleaned is None:
            return _err(HTTPStatus.BAD_REQUEST, "mbid must be a non-empty string")
        argv = [*self._base_argv("find", album_dir), "--mbid", cleaned]
        if self.rules_path is not None:
            argv.extend(["--rules", str(self.rules_path)])
        if self.sources_path is not None:
            argv.extend(["--sources", str(self.sources_path)])

        def _execute() -> ReviewResponse:
            code, stdout, stderr = self._run(argv)
            if code != 0:
                return self._run_failed(code, stdout, stderr)
            try:
                proposal = ti_proposal.load_proposal(album_dir)
            except (ConfigError, OSError) as err:
                return _json_response(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {
                        "ok": False,
                        "error": self._scrub(f"could not reload proposal: {err}"),
                        "queue": self._snapshot(),
                    },
                )
            if proposal is None:
                return _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {
                        "ok": False,
                        "error": "no proposal saved after fetch",
                        "queue": self._snapshot(),
                    },
                )
            refreshed = td_identify_queue.build_entry(
                album_dir,
                str(entry["album"]),
                proposal,
                genre_policy=self._settings.genre_policy,
                write_musicbrainz_ids=self._settings.write_musicbrainz_ids,
                compilation_artist=self._compilation_artist,
            )
            if refreshed["error"] is not None:
                return _err(HTTPStatus.BAD_REQUEST, str(refreshed["error"]))
            with self._lock:
                self._queue = [
                    refreshed if item["album_path"] == str(album_dir) else item
                    for item in self._queue
                ]
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "album": str(entry["album"]),
                    "proposal": refreshed,
                    "queue": self._snapshot(),
                },
            )

        return self._run_album_op(album_dir, _execute)

    def _handle_dismiss(self, payload: Mapping[str, object]) -> ReviewResponse:
        target = self._target_or_error(payload)
        if isinstance(target, ReviewResponse):
            return target
        entry, album_dir = target

        def _execute() -> ReviewResponse:
            code, stdout, stderr = self._run(
                [*self._base_argv("find", album_dir), "--dismiss"]
            )
            if code != 0:
                return self._run_failed(code, stdout, stderr)
            self._remove_from_queue(album_dir, applied=False)
            return _json_response(
                HTTPStatus.OK,
                {"ok": True, "album": str(entry["album"]), "queue": self._snapshot()},
            )

        return self._run_album_op(album_dir, _execute)

    def handle_get(self, path: str, headers: Mapping[str, str]) -> ReviewResponse:
        """Handle ``GET /`` and ``GET /api/queue`` with Host/Origin validation."""
        host_err = td_identify_http.check_host(headers, self.host)
        if host_err is not None:
            return host_err
        self._record_activity(self._clock())
        route = path.split("?", 1)[0]
        if route == "/":
            body = td_identify_page.render_identify_page(
                csrf_token=self.token, nonce=self.nonce
            ).encode("utf-8")
            return ReviewResponse(HTTPStatus.OK, "text/html; charset=utf-8", body)
        if route == "/api/queue":
            origin_err = td_identify_http.check_origin(headers, self.host)
            if origin_err is not None:
                return origin_err
            return _json_response(
                HTTPStatus.OK, {"ok": True, "queue": self._snapshot()}
            )
        return _json_response(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def handle_post(
        self, path: str, headers: Mapping[str, str], body: bytes
    ) -> ReviewResponse:
        """Handle Host/Origin/CSRF-protected POST endpoints."""
        for err in (
            td_identify_http.check_host(headers, self.host),
            td_identify_http.check_origin(headers, self.host),
        ):
            if err is not None:
                return err
        route = path.split("?", 1)[0]
        supplied = _header_value(headers, CSRF_HEADER)
        authed = td_identify_http.token_matches(supplied, self.token)
        if not authed and route == "/api/close" and not supplied:
            authed = td_identify_http.beacon_token_matches(body, self.token)
        if not authed:
            return _json_response(
                HTTPStatus.FORBIDDEN, {"ok": False, "error": "missing or invalid token"}
            )
        now = self._clock()
        if route == "/api/close":
            if td_identify_http.is_pagehide_beacon(body):
                self._record_activity(now, grace_s=td_identify_http.RELOAD_GRACE_S)
            else:
                self._record_activity(now, clear_deadline=False)
                self.done_event.set()
            return _json_response(HTTPStatus.OK, {"ok": True})
        self._record_activity(now)
        if route not in ("/api/apply", "/api/fetch-mbid", "/api/dismiss"):
            return _json_response(
                HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}
            )
        parsed = td_identify_http.parse_json_body(body)
        if isinstance(parsed, ReviewResponse):
            return parsed
        if route == "/api/apply":
            return self._handle_apply(parsed)
        return (
            self._handle_fetch_mbid(parsed)
            if route == "/api/fetch-mbid"
            else self._handle_dismiss(parsed)
        )


def serve_identify_review(
    *,
    album: Path | None = None,
    library: Path | None = None,
    rules_path: Path | None = None,
    sources_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    open_browser: Callable[[str], object] | None = None,
    run_identify_fn: IdentifyRunner | None = None,
    server_factory: Callable[[IdentifyReviewApp], td_identify_http.RunningServer]
    | None = None,
    auto_refresh: bool = False,
    refresh_fn: Callable[[Path], int] | None = None,
    stream: TextIO | None = None,
    timeout_s: float = 3540.0,
    idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_S,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Serve the identify proposal-review UI on ``127.0.0.1:0`` until closed."""
    out = sys.stdout if stream is None else stream
    opener = (
        td_identify_http.open_default_browser if open_browser is None else open_browser
    )
    factory = (
        td_identify_http.ReviewServer if server_factory is None else server_factory
    )
    app = IdentifyReviewApp(
        token=secrets.token_urlsafe(24),
        album=album,
        library=library,
        rules_path=rules_path,
        sources_path=sources_path,
        environ=environ,
        run_identify_fn=run_identify_fn,
        auto_refresh=auto_refresh,
        clock=clock,
    )
    server = factory(app)
    server.start()
    try:
        opener(server.url)
        td_identify_http.wait_for_close(
            app.done_event,
            lambda: app.last_activity,
            timeout_s=timeout_s,
            idle_timeout_s=idle_timeout_s,
            clock=clock,
            get_close_deadline=lambda: app.close_deadline,
            is_busy=app.has_in_flight,
        )
    except KeyboardInterrupt:  # pragma: no cover
        pass
    finally:
        server.stop()
    refresh_code = (
        td_identify_http.run_post_review_refresh(app.changed_tracks, refresh_fn)
        if auto_refresh and refresh_fn is not None
        else 0
    )
    summary = td_identify_http.format_review_summary(
        app.applied_count, app.dismissed_count, app.remaining_count, app.album
    )
    print(summary, file=out, flush=True)
    return refresh_code
