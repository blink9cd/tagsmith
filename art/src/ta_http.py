"""The art half's one network seam: a bounded HTTPS GET through `bounded_fetch`.

`bounded_fetch` decides what may be requested (https with a host, printable headers),
follows redirects only to https and keeps headers in-origin, and bounds the body in
size and time; this module picks the limit per call (an API reply or an image) and
turns every failure into `SourceUnavailableError` without quoting a header, so a
Discogs token never reaches a message.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
from collections.abc import Mapping
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import bounded_fetch
from ta_types import (
    JSON_LIMIT_BYTES,
    SOURCE_LABELS,
    TIMEOUT_SECONDS,
    Fetch,
    SourceName,
    SourceUnavailableError,
)

#: The generic client name every source is sent; a contact is added only when set.
CLIENT_NAME: Final = "tagsmith"
#: The only hosts a set contact goes to: MusicBrainz asks API clients to name one, and
#: the Cover Art Archive is its sister service. Image hosts and the other sources never
#: see it.
CONTACT_HOSTS: Final = frozenset({"musicbrainz.org", "coverartarchive.org"})


def user_agent(version: str, contact: str | None) -> str:
    """Return the User-Agent: the client name and version, plus the contact if set."""
    base = f"{CLIENT_NAME}/{version}"
    return f"{base} ( {contact} )" if contact else base


def base_headers(version: str, contact: str | None) -> dict[str, str]:
    """Return the headers every request carries."""
    return {"User-Agent": user_agent(version, contact), "Accept": "*/*"}


def headers_for(url: str, version: str, contact: str | None) -> dict[str, str]:
    """Return the headers for a request to *url*: the contact only for a contact host.

    The host is compared exactly (letter case aside), so a look-alike such as
    ``musicbrainz.org.example`` is no contact host.
    """
    parsed = urllib.parse.urlsplit(url)
    is_contact = parsed.scheme.lower() == "https" and parsed.hostname in CONTACT_HOSTS
    return base_headers(version, contact if is_contact else None)


def real_fetch(
    url: str, *, timeout: float, limit: int, headers: Mapping[str, str]
) -> bytes:
    """GET *url*: each socket operation bounded by *timeout*, the body by *limit* bytes.

    A refused URL or header raises `ValueError` before any connection is opened. The
    opener is built through `bounded_fetch`, so redirects stay https and in-origin.
    """
    request = bounded_fetch.build_request(url, headers)
    opener = bounded_fetch.build_opener(headers)
    with opener.open(request, timeout=timeout) as response:
        return bounded_fetch.read_body(response, limit=limit)


def get_json(
    fetch: Fetch, url: str, headers: Mapping[str, str], source: SourceName
) -> object:
    """GET *url* as JSON; raise `SourceUnavailableError` naming *source* on any failure.

    The message holds the source's label and an HTTP code or exception type only, never
    a header, a URL, or an exception's own text (which may quote either).
    """
    label = SOURCE_LABELS[source]
    try:
        body = fetch(
            url, timeout=TIMEOUT_SECONDS, limit=JSON_LIMIT_BYTES, headers=headers
        )
    except urllib.error.HTTPError as error:
        error.close()
        raise SourceUnavailableError(f"{label}: HTTP {error.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as error:
        raise SourceUnavailableError(f"{label}: {type(error).__name__}") from None
    try:
        return json.loads(body)
    # ValueError covers both decode errors and CPython's over-long integer refusal;
    # RecursionError is what deeply nested input raises.
    except (ValueError, RecursionError):
        raise SourceUnavailableError(f"{label}: the reply is not JSON") from None
