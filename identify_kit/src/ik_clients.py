"""AcoustID, fpcalc, and MusicBrainz API clients for `identify_kit`.

Entry point assumptions: imported via `identify_kit.py`, which puts `bounded_run` and
`bounded_fetch` on ``sys.path`` before loading this module.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import time
import urllib.error
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import bounded_fetch
import bounded_run
from ik_models import ReleaseCandidate
from ik_parse import parse_release_object

#: Per-call timeout for `fpcalc` subprocess invocations.
FPCALC_TIMEOUT_SECONDS: Final[float] = 30.0
#: Per-call socket timeout for AcoustID and MusicBrainz HTTPS requests.
HTTP_TIMEOUT_SECONDS: Final[float] = 15.0
#: Minimum spacing between MusicBrainz API requests per MusicBrainz etiquette.
MB_MIN_INTERVAL_SECONDS: Final[float] = 1.0
#: MusicBrainz web-service v2 base URL.
MB_API_BASE: Final[str] = "https://musicbrainz.org/ws/2"
#: AcoustID lookup endpoint URL.
ACOUSTID_API_URL: Final[str] = "https://api.acoustid.org/v2/lookup"
#: Maximum release search results requested from MusicBrainz.
MB_SEARCH_LIMIT: Final[int] = 10
#: Default User-Agent when a caller invokes `lookup_acoustid` without one.
DEFAULT_USER_AGENT: Final[str] = "identify_kit/1.0 (local-cli)"
#: HTTP status codes from MusicBrainz that merit bounded retry with backoff.
_MB_RETRY_CODES: Final[frozenset[int]] = frozenset({429, 503})
#: Maximum attempts for a single MusicBrainz GET request (1 initial + 2 retries).
_MB_MAX_ATTEMPTS: Final[int] = 3
#: Escalating retry backoff delays (seconds) when no Retry-After header is given.
_MB_BACKOFF_SECONDS: Final[tuple[float, ...]] = (1.5, 3.0)
#: Clamp range (seconds) for server-provided Retry-After delays.
_MB_RETRY_AFTER_MIN: Final[float] = 1.0
_MB_RETRY_AFTER_MAX: Final[float] = 10.0

#: Canonical 36-character UUID pattern (ASCII hex only).
_UUID_RE: Final[re.Pattern[str]] = re.compile(
    r"\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
#: Accepted MusicBrainz release URL hostnames.
_MB_HOSTS: Final[frozenset[str]] = frozenset({"musicbrainz.org", "www.musicbrainz.org"})
#: Lucene special characters escaped in MusicBrainz search queries.
_LUCENE_SPECIAL_RE: Final[re.Pattern[str]] = re.compile(r'([+\-!(){}\[\]^"~*?:\\/])')

#: Injectable subprocess seam: `(argv, timeout) -> CompletedProcess[str]`.
RunFn = Callable[[Sequence[str], float], subprocess.CompletedProcess[str]]
#: Injectable HTTPS GET seam: `(url, timeout, headers) -> bytes`.
FetchFn = Callable[[str, float, Mapping[str, str]], bytes]
#: Injectable sleep seam for rate limiting and retry backoff.
SleepFn = Callable[[float], None]
#: Injectable monotonic clock seam for deterministic rate-limit testing.
ClockFn = Callable[[], float]


class IdentifyClientError(RuntimeError):
    """Raised when `fpcalc`, AcoustID, or MusicBrainz fails or returns invalid data."""


@dataclass(frozen=True)
class Fingerprint:
    """Chromaprint duration and fingerprint emitted by `fpcalc`."""

    duration_seconds: float
    fingerprint: str


@dataclass(frozen=True)
class AcoustIdMatch:
    """MusicBrainz recording IDs and ordered release IDs returned by AcoustID."""

    recording_ids: frozenset[str]
    release_ids: tuple[str, ...]


class MusicBrainzPacer:
    """Enforces minimum monotonic spacing between MusicBrainz requests across calls."""

    def __init__(
        self,
        min_interval: float = MB_MIN_INTERVAL_SECONDS,
        clock_fn: ClockFn = time.monotonic,
        sleep_fn: SleepFn = time.sleep,
    ) -> None:
        """Configure minimum interval (seconds) and injectable clock/sleep seams."""
        if min_interval < 0.0:
            raise ValueError("min_interval must be non-negative")
        self._min_interval = min_interval
        self._clock = clock_fn
        self._sleep = sleep_fn
        self._last_request_at: float | None = None

    def wait(self) -> None:
        """Sleep for the remaining interval since the previous request, if any."""
        now = self._clock()
        if self._last_request_at is not None:
            elapsed = now - self._last_request_at
            if elapsed < self._min_interval:
                self._sleep(self._min_interval - elapsed)
        self._last_request_at = self._clock()

    def _wait_retry(self, delay: float, *, sleep_fn: SleepFn | None = None) -> None:
        """Sleep at least `max(delay, min_interval)` and record the request timestamp."""
        sleeper = self._sleep if sleep_fn is None else sleep_fn
        sleeper(max(delay, self._min_interval))
        self._last_request_at = self._clock()


def _default_run(
    argv: Sequence[str], timeout: float
) -> subprocess.CompletedProcess[str]:
    """Production subprocess seam delegating to `bounded_run.run_bounded`."""
    return bounded_run.run_bounded(
        argv, timeout=timeout
    )  # pragma: no cover - real OS seam


def _default_fetch(url: str, timeout: float, headers: Mapping[str, str]) -> bytes:
    """Production HTTPS seam delegating to `bounded_fetch.fetch_url`."""
    return bounded_fetch.fetch_url(
        url, timeout, headers
    )  # pragma: no cover - real net seam


# fuzz-target
def parse_mbid(raw: str) -> str:
    """Parse a canonical 36-char UUID or MusicBrainz release URL into a lowercase UUID.

    Accepts a bare UUID (case-insensitive, surrounding whitespace ignored) or an HTTPS
    URL of the form ``https://musicbrainz.org/release/<uuid>...``. Raises `ValueError`
    for any other input.
    """
    cleaned = raw.strip()
    if not cleaned or not cleaned.isascii():
        raise ValueError("MBID must be a non-empty ASCII UUID or MusicBrainz URL")
    if _UUID_RE.fullmatch(cleaned):
        return cleaned.lower()
    if bounded_fetch.https_url_or_none(cleaned) is None:
        raise ValueError("MBID is neither a valid UUID nor an https MusicBrainz URL")
    parts = urllib.parse.urlsplit(cleaned)
    host = (parts.hostname or "").lower()
    if host not in _MB_HOSTS:
        raise ValueError("MBID URL must point to musicbrainz.org")
    segments = [seg for seg in parts.path.split("/") if seg]
    if len(segments) < 2 or segments[0].lower() != "release":
        raise ValueError("MBID URL path must start with /release/<uuid>")
    candidate = segments[1]
    if not _UUID_RE.fullmatch(candidate):
        raise ValueError("MBID URL does not contain a valid 36-char UUID")
    return candidate.lower()


def run_fpcalc(path: Path, *, run_fn: RunFn | None = None) -> Fingerprint:
    """Run ``fpcalc -json <path>`` and parse its duration and fingerprint.

    Raises `IdentifyClientError` on missing binary (preserving `FileNotFoundError` as
    ``__cause__``), timeout, OS failure, non-zero exit, or malformed JSON output.
    """
    runner = _default_run if run_fn is None else run_fn
    argv = ["fpcalc", "-json", str(path.absolute())]
    try:
        proc = runner(argv, FPCALC_TIMEOUT_SECONDS)
    except FileNotFoundError as exc:
        raise IdentifyClientError("fpcalc not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise IdentifyClientError(
            f"fpcalc timed out after {FPCALC_TIMEOUT_SECONDS}s on {path.name}"
        ) from exc
    except OSError as exc:
        raise IdentifyClientError(f"fpcalc failed to execute: {exc}") from exc

    if proc.returncode != 0:
        detail = proc.stderr.strip() or f"exit status {proc.returncode}"
        raise IdentifyClientError(f"fpcalc exited {proc.returncode}: {detail}")

    try:
        payload: object = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise IdentifyClientError(f"fpcalc returned invalid JSON: {exc}") from exc

    if not isinstance(payload, dict):
        raise IdentifyClientError("fpcalc JSON output must be an object")
    duration = payload.get("duration")
    fp_text = payload.get("fingerprint")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        raise IdentifyClientError("fpcalc output missing positive numeric 'duration'")
    try:
        duration_f = float(duration)
    except OverflowError as exc:
        raise IdentifyClientError(
            "fpcalc output missing positive numeric 'duration'"
        ) from exc
    if not math.isfinite(duration_f) or duration_f <= 0.0:
        raise IdentifyClientError("fpcalc output missing positive numeric 'duration'")
    if not isinstance(fp_text, str) or not fp_text.strip():
        raise IdentifyClientError("fpcalc output missing non-empty 'fingerprint'")
    return Fingerprint(duration_seconds=duration_f, fingerprint=fp_text.strip())


def lookup_acoustid(
    fp: Fingerprint,
    api_key: str,
    *,
    fetch_fn: FetchFn | None = None,
    user_agent: str = DEFAULT_USER_AGENT,
) -> AcoustIdMatch:
    """Query AcoustID for recording IDs and release IDs matching *fp*.

    Requests ``meta=recordings+releaseids`` literally in the query string. Error
    messages intentionally never echo *api_key* or the full query URL.
    """
    fetcher = _default_fetch if fetch_fn is None else fetch_fn
    if not math.isfinite(fp.duration_seconds) or fp.duration_seconds <= 0.0:
        raise IdentifyClientError("AcoustID lookup requires finite positive duration")
    query = urllib.parse.urlencode(
        {
            "client": api_key,
            "duration": str(int(round(fp.duration_seconds))),
            "fingerprint": fp.fingerprint,
        }
    )
    url = f"{ACOUSTID_API_URL}?meta=recordings+releaseids&{query}"
    headers = {"User-Agent": user_agent, "Accept": "application/json"}
    try:
        body = fetcher(url, HTTP_TIMEOUT_SECONDS, headers)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        # Never embed `url` or `exc` text that might quote the API key query parameter.
        raise IdentifyClientError(
            f"AcoustID lookup failed ({type(exc).__name__})"
        ) from None

    try:
        data: object = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IdentifyClientError(f"AcoustID returned invalid JSON: {exc}") from exc

    if not isinstance(data, dict) or data.get("status") != "ok":
        raise IdentifyClientError("AcoustID lookup returned non-ok status")

    recording_ids: set[str] = set()
    release_ids: list[str] = []
    seen_releases: set[str] = set()
    results = data.get("results")
    if isinstance(results, list):
        for result in results:
            if not isinstance(result, dict):
                continue
            recordings = result.get("recordings")
            if not isinstance(recordings, list):
                continue
            for rec in recordings:
                if not isinstance(rec, dict):
                    continue
                rec_id = rec.get("id")
                if isinstance(rec_id, str) and rec_id.strip():
                    recording_ids.add(rec_id.strip().lower())
                releases = rec.get("releases")
                if not isinstance(releases, list):
                    continue
                for rel in releases:
                    if not isinstance(rel, dict):
                        continue
                    rel_raw = rel.get("id")
                    if not isinstance(rel_raw, str):
                        continue
                    try:
                        canonical = parse_mbid(rel_raw)
                    except ValueError:
                        continue
                    if canonical not in seen_releases:
                        seen_releases.add(canonical)
                        release_ids.append(canonical)
    return AcoustIdMatch(
        recording_ids=frozenset(recording_ids),
        release_ids=tuple(release_ids),
    )


def _retry_delay_seconds(exc: urllib.error.HTTPError, attempt: int) -> float:
    """Compute bounded retry delay from Retry-After or escalating backoff."""
    raw_header = exc.headers.get("Retry-After") if exc.headers is not None else None
    if isinstance(raw_header, str):
        try:
            parsed = float(raw_header.strip())
            if parsed > 0:
                return max(_MB_RETRY_AFTER_MIN, min(_MB_RETRY_AFTER_MAX, parsed))
        except ValueError:
            pass
    idx = min(attempt, len(_MB_BACKOFF_SECONDS) - 1)
    return _MB_BACKOFF_SECONDS[idx]


def _fetch_mb_json(
    url: str,
    *,
    user_agent: str,
    pacer: MusicBrainzPacer | None,
    fetch_fn: FetchFn | None,
    sleep_fn: SleepFn | None,
) -> dict[str, object]:
    """Rate-limited HTTPS GET against MusicBrainz with bounded 429/503 retry."""
    fetcher = _default_fetch if fetch_fn is None else fetch_fn
    if pacer is None:
        default_sleep = time.sleep if sleep_fn is None else sleep_fn
        active_pacer = MusicBrainzPacer(sleep_fn=default_sleep)
    else:
        active_pacer = pacer
    headers = {"User-Agent": user_agent, "Accept": "application/json"}
    body: bytes | None = None
    for attempt in range(_MB_MAX_ATTEMPTS):
        if attempt == 0:
            active_pacer.wait()
        try:
            body = fetcher(url, HTTP_TIMEOUT_SECONDS, headers)
            break
        except urllib.error.HTTPError as exc:
            delay = _retry_delay_seconds(exc, attempt)
            code = exc.code
            exc.close()
            if code in _MB_RETRY_CODES and attempt + 1 < _MB_MAX_ATTEMPTS:
                active_pacer._wait_retry(delay, sleep_fn=sleep_fn)
                continue
            raise IdentifyClientError(f"MusicBrainz request failed: {exc}") from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise IdentifyClientError(f"MusicBrainz request failed: {exc}") from exc
    assert body is not None  # pragma: no cover - loop always sets body or raises
    try:
        parsed: object = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise IdentifyClientError(f"MusicBrainz returned invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise IdentifyClientError("MusicBrainz JSON response must be an object")
    return parsed


def _escape_lucene(term: str) -> str:
    """Escape Lucene query syntax characters inside a quoted phrase."""
    return _LUCENE_SPECIAL_RE.sub(r"\\\1", term.strip())


def search_musicbrainz_releases(
    artist: str,
    album: str,
    track_count: int,
    *,
    user_agent: str,
    pacer: MusicBrainzPacer | None = None,
    fetch_fn: FetchFn | None = None,
    sleep_fn: SleepFn | None = None,
) -> list[str]:
    """Search MusicBrainz releases and return deduplicated canonical MBIDs."""
    clauses: list[str] = []
    if artist.strip():
        clauses.append(f'artist:"{_escape_lucene(artist)}"')
    if album.strip():
        clauses.append(f'release:"{_escape_lucene(album)}"')
    if track_count > 0:
        clauses.append(f"tracks:{track_count}")
    if not clauses:
        return []
    params = urllib.parse.urlencode(
        {"query": " AND ".join(clauses), "fmt": "json", "limit": str(MB_SEARCH_LIMIT)}
    )
    url = f"{MB_API_BASE}/release?{params}"
    data = _fetch_mb_json(
        url, user_agent=user_agent, pacer=pacer, fetch_fn=fetch_fn, sleep_fn=sleep_fn
    )
    raw_releases = data.get("releases")
    if not isinstance(raw_releases, list):
        return []
    mbids: list[str] = []
    seen: set[str] = set()
    for item in raw_releases:
        if not isinstance(item, Mapping):
            continue
        raw_id = item.get("id")
        if not isinstance(raw_id, str):
            continue
        try:
            canonical = parse_mbid(raw_id)
        except ValueError:
            continue
        if canonical not in seen:
            seen.add(canonical)
            mbids.append(canonical)
    return mbids


def fetch_musicbrainz_release(
    mbid: str,
    *,
    user_agent: str,
    pacer: MusicBrainzPacer | None = None,
    fetch_fn: FetchFn | None = None,
    sleep_fn: SleepFn | None = None,
) -> ReleaseCandidate:
    """Fetch full release details (tracks, MBIDs, release-group, and genres)."""
    canonical = parse_mbid(mbid)
    url = (
        f"{MB_API_BASE}/release/{canonical}"
        "?fmt=json&inc=recordings+artist-credits+media+release-groups+genres"
    )
    data = _fetch_mb_json(
        url, user_agent=user_agent, pacer=pacer, fetch_fn=fetch_fn, sleep_fn=sleep_fn
    )
    candidate = parse_release_object(data, parse_mbid_fn=parse_mbid)
    if candidate is None:
        raise IdentifyClientError(f"MusicBrainz release {canonical} response invalid")
    return candidate
