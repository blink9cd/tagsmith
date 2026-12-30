"""Loopback HTTP server for the Tagsmith visual ``rules.toml`` editor.

Separates the pure HTTP request dispatcher (``RulesEditorApp``) from the thin
``127.0.0.1:0`` ``ThreadingHTTPServer`` wrapper (``_EditorServer`` / ``_EditorHandler``)
so every endpoint, Host/Origin DNS-rebinding check, CSRF check, body limit, real-loader
validation, and atomic save can be unit-tested deterministically without opening a socket,
while production runs bind strictly to loopback on an ephemeral port.

Entry point assumptions: called by ``td_dispatch`` for the ``edit-rules`` global Dock
action, or directly in tests with injectable ``open_browser`` / ``server_factory`` seams.
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import sys
import threading
import time
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Final, Protocol, TextIO

import td_activity
import td_rules_codec
import td_rules_page
from ts_errors import ConfigError

#: Loopback-only bind address so no remote host can reach the editor.
_LOOPBACK: Final = "127.0.0.1"
#: Upper bound on JSON POST payloads (well above any real rules.toml).
MAX_BODY_BYTES: Final = 256 * 1024
#: Header name carrying the per-session CSRF token on POST requests.
CSRF_HEADER: Final = "X-Tagsmith-Token"
#: Per-connection socket timeout on accepted loopback HTTP connections.
_SOCKET_TIMEOUT_S: Final = 30.0
#: Idle timeout (seconds) releasing the Dock drainer if the browser tab is closed/lost.
DEFAULT_IDLE_TIMEOUT_S: Final = 300.0
#: Grace period (seconds) after a ``pagehide`` beacon so browser reloads do not kill the server.
_RELOAD_GRACE_S: Final = 2.0
#: Maximum wait slice so a newly-set ``close_deadline`` is noticed promptly.
_WAIT_SLICE_S: Final = 0.25


@dataclass(frozen=True)
class EditorResponse:
    """One HTTP response produced by ``RulesEditorApp``."""

    status: HTTPStatus
    content_type: str
    body: bytes


def _json_response(status: HTTPStatus, payload: Mapping[str, object]) -> EditorResponse:
    """Serialize *payload* as UTF-8 JSON with *status*."""
    return EditorResponse(
        status=status,
        content_type="application/json; charset=utf-8",
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


def _extract_toml(payload: Mapping[str, object]) -> str:
    """Resolve *payload* (``mode: 'raw'`` or ``mode: 'form'``) into validated TOML text."""
    mode = payload.get("mode")
    if mode == "raw":
        raw = payload.get("toml")
        if not isinstance(raw, str):
            raise ConfigError("raw mode requires a 'toml' string")
        td_rules_codec.validate_rules_text(raw)
        return raw
    if mode == "form":
        state = payload.get("state")
        if not isinstance(state, Mapping):
            raise ConfigError("form mode requires a 'state' object")
        return td_rules_codec.render_rules_toml(state)
    raise ConfigError("mode must be 'form' or 'raw'")


def _header_value(headers: Mapping[str, str], name: str) -> str:
    """Look up HTTP header *name* case-insensitively."""
    lower = name.lower()
    for key, value in headers.items():
        if key.lower() == lower:
            return value
    return ""


class RulesEditorApp(td_activity.ActivityMixin):
    """Stateful HTTP application for one visual ``rules.toml`` editor session."""

    def __init__(
        self,
        rules_path: Path,
        environ: Mapping[str, str],
        token: str,
        *,
        nonce: str = "",
        host: str = "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Initialize one rules editor session bound to *rules_path*, *token*, and *host*."""
        self.rules_path = rules_path
        self.environ = environ
        self.token = token
        self.nonce = nonce or secrets.token_urlsafe(18)
        self.host = host
        self._clock = clock
        self._last_activity = clock()
        self._close_deadline: float | None = None
        self.saved = False
        self.done_event = threading.Event()
        self._lock = threading.Lock()
        self._op_lock = threading.Lock()
        self._in_flight = 0

    def has_in_flight(self) -> bool:
        """Return True while a validate/save request is actively running."""
        with self._lock:
            return self._in_flight > 0

    def set_host(self, host: str) -> None:
        """Record the bound ``127.0.0.1:<port>`` authority for Host/Origin checks."""
        self.host = host

    @property
    def csp(self) -> str:
        """Return the strict per-session Content-Security-Policy header using ``self.nonce``."""
        return (
            f"default-src 'none'; script-src 'nonce-{self.nonce}'; "
            f"style-src 'nonce-{self.nonce}'; connect-src 'self'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )

    def _check_host(self, headers: Mapping[str, str]) -> EditorResponse | None:
        """Reject any request whose ``Host`` header does not match the bound loopback port."""
        supplied = _header_value(headers, "Host")
        if supplied != self.host:
            return _json_response(
                HTTPStatus.FORBIDDEN, {"ok": False, "error": "invalid Host header"}
            )
        return None

    def _check_origin(self, headers: Mapping[str, str]) -> EditorResponse | None:
        """Reject any present ``Origin`` header that does not match ``http://<self.host>``."""
        origin = _header_value(headers, "Origin")
        if origin and origin != f"http://{self.host}":
            return _json_response(
                HTTPStatus.FORBIDDEN, {"ok": False, "error": "invalid Origin header"}
            )
        return None

    def handle_get(self, path: str, headers: Mapping[str, str]) -> EditorResponse:
        """Handle ``GET /`` and ``GET /api/rules`` with Host/Origin validation."""
        host_err = self._check_host(headers)
        if host_err is not None:
            return host_err
        self._record_activity(self._clock())
        route = path.split("?", 1)[0]
        if route == "/":
            body = td_rules_page.render_editor_html(
                self.token, nonce=self.nonce
            ).encode("utf-8")
            return EditorResponse(HTTPStatus.OK, "text/html; charset=utf-8", body)
        if route == "/api/rules":
            origin_err = self._check_origin(headers)
            if origin_err is not None:
                return origin_err
            try:
                loaded = td_rules_codec.load_rules_for_editor(
                    self.rules_path, self.environ
                )
                toml_text = (
                    loaded.raw_text
                    if loaded.raw_text is not None
                    else td_rules_codec.render_rules_toml(loaded.state)
                )
            except ConfigError as error:
                return _json_response(
                    HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)}
                )
            return _json_response(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "path": str(loaded.path),
                    "exists": loaded.raw_text is not None,
                    "state": loaded.state,
                    "toml": toml_text,
                    "error": loaded.error,
                },
            )
        return _json_response(HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"})

    def _token_matches(self, candidate: str) -> bool:
        """Constant-time compare *candidate* against the session CSRF token."""
        if not candidate:
            return False
        try:
            return hmac.compare_digest(
                candidate.encode("utf-8"), self.token.encode("utf-8")
            )
        except UnicodeEncodeError:
            return False

    def _beacon_token_matches(self, body: bytes) -> bool:
        """Extract ``{"token": ...}`` from a ``sendBeacon`` close body and verify it."""
        if not body or len(body) > MAX_BODY_BYTES:
            return False
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
            return False
        raw = parsed.get("token") if isinstance(parsed, Mapping) else None
        return isinstance(raw, str) and self._token_matches(raw)

    def handle_post(
        self, path: str, headers: Mapping[str, str], body: bytes
    ) -> EditorResponse:
        """Handle Host/Origin/CSRF-protected ``/api/validate``, ``/api/save``, and ``/api/close``."""
        host_err = self._check_host(headers)
        if host_err is not None:
            return host_err
        origin_err = self._check_origin(headers)
        if origin_err is not None:
            return origin_err
        route = path.split("?", 1)[0]
        supplied = _header_value(headers, CSRF_HEADER)
        authed = self._token_matches(supplied) or (
            route == "/api/close" and not supplied and self._beacon_token_matches(body)
        )
        if not authed:
            return _json_response(
                HTTPStatus.FORBIDDEN, {"ok": False, "error": "missing or invalid token"}
            )
        now = self._clock()
        if route == "/api/close":
            if _is_pagehide_beacon(body):
                self._record_activity(now, grace_s=_RELOAD_GRACE_S)
            else:
                self._record_activity(now, clear_deadline=False)
                self.done_event.set()
            return _json_response(HTTPStatus.OK, {"ok": True})
        self._record_activity(now)
        if route not in ("/api/validate", "/api/save"):
            return _json_response(
                HTTPStatus.NOT_FOUND, {"ok": False, "error": "not found"}
            )
        if len(body) > MAX_BODY_BYTES:
            return _json_response(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"ok": False, "error": f"request exceeds {MAX_BODY_BYTES} bytes"},
            )
        try:
            parsed = json.loads((body or b"{}").decode("utf-8"))
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            ValueError,
            RecursionError,
        ) as error:
            return _json_response(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": f"invalid JSON: {error}"},
            )
        if not isinstance(parsed, Mapping):
            return _json_response(
                HTTPStatus.BAD_REQUEST,
                {"ok": False, "error": "request body must be a JSON object"},
            )
        with self._lock:
            self._in_flight += 1
        try:
            with self._op_lock:
                try:
                    toml_text = _extract_toml(parsed)
                    if route == "/api/save":
                        rules, art = td_rules_codec.save_rules_text(
                            self.rules_path, toml_text
                        )
                        self.saved = True
                    else:
                        rules, art = td_rules_codec.validate_rules_text(toml_text)
                    normalized_state = td_rules_codec.rules_state_from_text(toml_text)
                except ConfigError as error:
                    return _json_response(
                        HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(error)}
                    )
        finally:
            with self._lock:
                self._in_flight -= 1
                self._last_activity = self._clock()
        return _json_response(
            HTTPStatus.OK,
            {
                "ok": True,
                "path": str(self.rules_path),
                "toml": toml_text,
                "state": normalized_state,
                "tags_digest": rules.digest,
                "art_digest": art.digest,
            },
        )


class _RunningServer(Protocol):
    """Minimal server protocol so ``run_rules_editor`` can be tested without sockets."""

    @property
    def url(self) -> str: ...

    def start(self) -> None: ...

    def stop(self) -> None: ...


class _EditorServer(ThreadingHTTPServer):  # pragma: no cover - live socket seam
    """``ThreadingHTTPServer`` binding strictly to ``127.0.0.1:0``."""

    daemon_threads = True

    def __init__(self, app: RulesEditorApp) -> None:
        super().__init__((_LOOPBACK, 0), _EditorHandler)
        self.app = app
        self.app.set_host(f"{_LOOPBACK}:{self.server_address[1]}")
        self._worker: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://{_LOOPBACK}:{self.server_address[1]}/"

    def start(self) -> None:
        self._worker = threading.Thread(target=self.serve_forever, daemon=True)
        self._worker.start()

    def stop(self) -> None:
        self.shutdown()
        self.server_close()
        if self._worker is not None:
            self._worker.join(timeout=5.0)


class _EditorHandler(BaseHTTPRequestHandler):  # pragma: no cover - live socket seam
    """Thin HTTP handler forwarding requests to ``RulesEditorApp``."""

    server: _EditorServer
    timeout = _SOCKET_TIMEOUT_S

    def log_message(self, format: str, *args: object) -> None:
        """Suppress noisy access logs so Dock stdout/stderr stays clean."""

    def _write_response(self, response: EditorResponse) -> None:
        try:
            self.send_response(response.status.value)
            self.send_header("Content-Type", response.content_type)
            self.send_header("Content-Length", str(len(response.body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", self.server.app.csp)
            self.end_headers()
            self.wfile.write(response.body)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass

    def do_GET(self) -> None:
        headers = {key: value for key, value in self.headers.items()}
        self._write_response(self.server.app.handle_get(self.path, headers))

    def do_POST(self) -> None:
        raw_len = self.headers.get("Content-Length", "0")
        try:
            length = int(raw_len)
        except ValueError:
            self._write_response(
                _json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "invalid Content-Length"},
                )
            )
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self._write_response(
                _json_response(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {"ok": False, "error": f"request exceeds {MAX_BODY_BYTES} bytes"},
                )
            )
            return
        try:
            body = self.rfile.read(length) if length else b""
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        headers = {key: value for key, value in self.headers.items()}
        self._write_response(self.server.app.handle_post(self.path, headers, body))


def _open_default_browser(url: str) -> None:  # pragma: no cover - live browser seam
    """Open *url* in the user's default browser."""
    webbrowser.open(url, new=2)


def _is_pagehide_beacon(body: bytes) -> bool:
    """Return True when *body* is a JSON object with ``reason == 'pagehide'``."""
    if not body or len(body) > MAX_BODY_BYTES:
        return False
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        return False
    return isinstance(parsed, Mapping) and parsed.get("reason") == "pagehide"


def _wait_for_close(
    app: RulesEditorApp,
    *,
    timeout_s: float,
    idle_timeout_s: float,
    clock: Callable[[], float],
) -> None:
    """Wait until *app* closes, *idle_timeout_s* elapses, or a pagehide grace expires."""
    deadline = clock() + timeout_s
    while not app.done_event.is_set():
        now = clock()
        hard_remaining = deadline - now
        if hard_remaining <= 0:
            break
        if app.has_in_flight():
            app.done_event.wait(timeout=min(hard_remaining, _WAIT_SLICE_S))
            continue
        remaining = min(hard_remaining, (app.last_activity + idle_timeout_s) - now)
        if app.close_deadline is not None:
            remaining = min(remaining, app.close_deadline - now)
        if remaining <= 0:
            break
        app.done_event.wait(timeout=min(remaining, _WAIT_SLICE_S))


def run_rules_editor(
    *,
    rules_path: Path | None = None,
    environ: Mapping[str, str] | None = None,
    open_browser: Callable[[str], None] = _open_default_browser,
    server_factory: Callable[[RulesEditorApp], _RunningServer] = _EditorServer,
    stream: TextIO | None = None,
    timeout_s: float = 3540.0,
    idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_S,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    """Serve the visual rules editor until closed, then print a Dock summary line."""
    env = os.environ if environ is None else environ
    out = sys.stdout if stream is None else stream
    loaded = td_rules_codec.load_rules_for_editor(rules_path, env)
    app = RulesEditorApp(
        loaded.path,
        env,
        secrets.token_urlsafe(24),
        clock=clock,
    )
    server = server_factory(app)
    server.start()
    try:
        open_browser(server.url)
        _wait_for_close(
            app, timeout_s=timeout_s, idle_timeout_s=idle_timeout_s, clock=clock
        )
    except KeyboardInterrupt:  # pragma: no cover - interactive SIGINT stop
        pass
    finally:
        server.stop()
    status = "saved" if app.saved else "unchanged"
    print(f"rules: {status} · {loaded.path}", file=out, flush=True)
    return 0
