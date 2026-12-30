"""Live ``127.0.0.1:0`` ``ThreadingHTTPServer`` wrapper for ``td_identify_server``."""

from __future__ import annotations

import hmac
import json
import subprocess
import sys
import tempfile
import threading
import webbrowser
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Final, Protocol

import ak_files
import atomic_write
import bounded_run
import td_tag_refresh
import ts_undo_state

#: Loopback-only bind address so remote hosts cannot reach the review server.
LOOPBACK: Final = "127.0.0.1"
#: Maximum accepted JSON POST payload bytes.
MAX_BODY_BYTES: Final = 256 * 1024
#: Per-connection socket timeout on accepted loopback connections.
_SOCKET_TIMEOUT_S: Final = 30.0
#: Timeout for each ``tagsmith.py identify`` subprocess invocation.
IDENTIFY_TIMEOUT_S: Final = 300.0
#: Idle timeout (seconds) releasing the Dock drainer if the browser tab is closed/lost.
DEFAULT_IDLE_TIMEOUT_S: Final = 300.0
#: Grace period (seconds) after a ``pagehide`` beacon so browser reloads do not kill the server.
RELOAD_GRACE_S: Final = 2.0
#: Maximum wait slice so a newly-set ``close_deadline`` is noticed promptly.
_WAIT_SLICE_S: Final = 0.25


def header_value(headers: Mapping[str, str], name: str) -> str:
    """Look up HTTP header *name* case-insensitively."""
    lower = name.lower()
    for key, value in headers.items():
        if key.lower() == lower:
            return value
    return ""


def valid_mbid(raw: object) -> str | None:
    """Return stripped non-dash *raw* MBID/URL, or None if invalid."""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    return cleaned if cleaned and not cleaned.startswith("-") else None


def default_run_identify(argv: list[str]) -> tuple[int, str, str]:
    """Run ``tagsmith.py identify`` capturing stdout and stderr."""
    try:
        done = bounded_run.run_bounded(argv, timeout=IDENTIFY_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return 124, "", "identify command timed out"
    except OSError as err:
        return 1, "", f"failed to run identify ({type(err).__name__})"
    return done.returncode, done.stdout, done.stderr


def token_matches(candidate: str, expected: str) -> bool:
    """Constant-time compare *candidate* against *expected*, rejecting surrogates."""
    if not candidate:
        return False
    try:
        return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))
    except UnicodeEncodeError:
        return False


def beacon_token_matches(body: bytes, expected: str) -> bool:
    """Return True if *body* is JSON ``{"token": ...}`` matching *expected*."""
    if not body or len(body) > MAX_BODY_BYTES:
        return False
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        return False
    raw = parsed.get("token") if isinstance(parsed, Mapping) else None
    return isinstance(raw, str) and token_matches(raw, expected)


def check_host(headers: Mapping[str, str], expected_host: str) -> ReviewResponse | None:
    """Reject any request whose ``Host`` header does not match *expected_host*."""
    if header_value(headers, "Host") != expected_host:
        return json_response(
            HTTPStatus.FORBIDDEN, {"ok": False, "error": "invalid Host header"}
        )
    return None


def check_origin(
    headers: Mapping[str, str], expected_host: str
) -> ReviewResponse | None:
    """Reject any present ``Origin`` header not matching ``http://<expected_host>``."""
    origin = header_value(headers, "Origin")
    if origin and origin != f"http://{expected_host}":
        return json_response(
            HTTPStatus.FORBIDDEN, {"ok": False, "error": "invalid Origin header"}
        )
    return None


def parse_json_body(body: bytes) -> Mapping[str, object] | ReviewResponse:
    """Decode and size-check a JSON object POST *body*."""
    if len(body) > MAX_BODY_BYTES:
        return json_response(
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
    ) as err:
        return json_response(
            HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"invalid JSON: {err}"}
        )
    if not isinstance(parsed, Mapping):
        return json_response(
            HTTPStatus.BAD_REQUEST,
            {"ok": False, "error": "request body must be a JSON object"},
        )
    return parsed


def is_pagehide_beacon(body: bytes) -> bool:
    """Return True when *body* is a JSON object with ``reason == 'pagehide'``."""
    if not body or len(body) > MAX_BODY_BYTES:
        return False
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        return False
    return isinstance(parsed, Mapping) and parsed.get("reason") == "pagehide"


def wait_for_close(
    done_event: threading.Event,
    get_last_activity: Callable[[], float],
    *,
    timeout_s: float,
    idle_timeout_s: float,
    clock: Callable[[], float],
    get_close_deadline: Callable[[], float | None] | None = None,
    is_busy: Callable[[], bool] | None = None,
) -> None:
    """Wait until *done_event* fires, *idle_timeout_s* elapses, or pagehide grace expires."""
    deadline = clock() + timeout_s
    while not done_event.is_set():
        now = clock()
        hard_remaining = deadline - now
        if hard_remaining <= 0:
            break
        if is_busy is not None and is_busy():
            done_event.wait(timeout=min(hard_remaining, _WAIT_SLICE_S))
            continue
        remaining = min(hard_remaining, (get_last_activity() + idle_timeout_s) - now)
        if get_close_deadline is not None:
            close_at = get_close_deadline()
            if close_at is not None:
                remaining = min(remaining, close_at - now)
        if remaining <= 0:
            break
        done_event.wait(timeout=min(remaining, _WAIT_SLICE_S))


def read_changed_lines(path: Path) -> list[str]:
    """Read non-blank lines from *path* without following symlinks or stripping spaces."""
    try:
        raw = ak_files.read_regular(
            path, td_tag_refresh.MAX_CHANGED_LIST_BYTES + 1, follow=False
        )
    except OSError:
        return []
    if len(raw) > td_tag_refresh.MAX_CHANGED_LIST_BYTES:
        return []
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return []
    return [line for line in text.splitlines() if line.strip()]


def run_post_review_refresh(
    tracks: list[str],
    refresh_fn: Callable[[Path], int],
) -> int:
    """Write *tracks* to a temp changed-list file and invoke *refresh_fn*."""
    if not tracks:
        return 0
    with tempfile.TemporaryDirectory(prefix="tagsmith-identify-review-") as tmp:
        changed_list = Path(tmp) / "changed.txt"
        atomic_write.replace_text(changed_list, "\n".join(tracks) + "\n")
        return refresh_fn(changed_list)


@dataclass(frozen=True)
class ReviewResponse:
    """One HTTP response produced by ``IdentifyReviewApp``."""

    status: HTTPStatus
    content_type: str
    body: bytes


def json_response(status: HTTPStatus, payload: Mapping[str, object]) -> ReviewResponse:
    """Serialize *payload* as UTF-8 JSON with *status*."""
    return ReviewResponse(
        status=status,
        content_type="application/json; charset=utf-8",
        body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
    )


class ReviewAppProtocol(Protocol):
    """Minimal app interface required by ``ReviewServer`` and ``_ReviewHandler``."""

    @property
    def csp(self) -> str:
        """Return the per-session Content-Security-Policy header value."""

    def set_host(self, host: str) -> None:
        """Record the bound ``127.0.0.1:<port>`` authority for Host/Origin checks."""

    def handle_get(self, path: str, headers: Mapping[str, str]) -> ReviewResponse:
        """Dispatch an HTTP GET request."""

    def handle_post(
        self, path: str, headers: Mapping[str, str], body: bytes
    ) -> ReviewResponse:
        """Dispatch an HTTP POST request."""


class RunningServer(Protocol):
    """Minimal server protocol so ``serve_identify_review`` is testable without sockets."""

    @property
    def url(self) -> str:
        """Return the bound loopback root URL."""

    def start(self) -> None:
        """Start accepting requests."""

    def stop(self) -> None:
        """Stop accepting requests and release resources."""


class ReviewServer(ThreadingHTTPServer):  # pragma: no cover - live socket seam
    """``ThreadingHTTPServer`` binding strictly to ``127.0.0.1:0``."""

    daemon_threads = True

    def __init__(self, app: ReviewAppProtocol) -> None:
        """Bind to an ephemeral loopback port and record the authority on *app*."""
        super().__init__((LOOPBACK, 0), _ReviewHandler)
        self.app = app
        self.app.set_host(f"{LOOPBACK}:{self.server_address[1]}")
        self._worker: threading.Thread | None = None

    @property
    def url(self) -> str:
        """Return the bound loopback root URL."""
        return f"http://{LOOPBACK}:{self.server_address[1]}/"

    def start(self) -> None:
        """Start serving in a daemon thread."""
        self._worker = threading.Thread(target=self.serve_forever, daemon=True)
        self._worker.start()

    def stop(self) -> None:
        """Shut down the server and join its worker thread."""
        self.shutdown()
        self.server_close()
        if self._worker is not None:
            self._worker.join(timeout=5.0)


class _ReviewHandler(BaseHTTPRequestHandler):  # pragma: no cover - live socket seam
    server: ReviewServer
    timeout = _SOCKET_TIMEOUT_S

    def log_message(self, format: str, *args: object) -> None:
        """Suppress access logs so Dock stdout/stderr stays clean."""

    def _write_response(self, response: ReviewResponse) -> None:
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
        self._write_response(
            self.server.app.handle_get(self.path, dict(self.headers.items()))
        )

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._write_response(
                json_response(
                    HTTPStatus.BAD_REQUEST,
                    {"ok": False, "error": "invalid Content-Length"},
                )
            )
            return
        if length < 0 or length > MAX_BODY_BYTES:
            self._write_response(
                json_response(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {"ok": False, "error": f"request exceeds {MAX_BODY_BYTES} bytes"},
                )
            )
            return
        try:
            body = self.rfile.read(length) if length else b""
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            return
        self._write_response(
            self.server.app.handle_post(self.path, dict(self.headers.items()), body)
        )


def format_review_summary(
    applied: int, dismissed: int, remaining: int, album: Path | None
) -> str:
    """Format the closing Dock summary line for an identify review session."""
    summary = (
        f"identify review: applied {applied} · "
        f"dismissed {dismissed} · remaining {remaining}"
    )
    if album is not None:
        suffix = ts_undo_state.undo_state_suffix(
            album,
            prog="tagsmith dock",
            notice=lambda line: print(line, file=sys.stderr),
        )
        if suffix:
            summary += " · " + " · ".join(f"{k} {v}" for k, v in suffix)
    return summary


def open_default_browser(url: str) -> None:  # pragma: no cover - live browser seam
    """Open *url* in the user's default browser."""
    webbrowser.open(url, new=2)
