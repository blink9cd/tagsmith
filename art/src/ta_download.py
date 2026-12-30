"""Download a candidate's image under the image cap and measure what arrived.

A source's own idea of the size is never trusted: the bytes are decoded (`probe`,
which refuses too many pixels before decoding) and measured.
"""

from __future__ import annotations

import http.client
import urllib.error
from collections.abc import Callable, Mapping, Sequence

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import bounded_fetch
import ta_image
from ta_types import (
    IMAGE_LIMIT_BYTES,
    SOURCE_LABELS,
    TIMEOUT_SECONDS,
    ArtError,
    Candidate,
    Fetch,
    ImageInfo,
    ImageRefusedError,
    MatchKind,
    Measured,
    SourceUnavailableError,
)


def download_image(
    fetch: Fetch, url: str, headers: Mapping[str, str]
) -> tuple[bytes, ImageInfo]:
    """Fetch *url* (https only) and measure it.

    Raises `ImageRefusedError` for a URL that is not https, a body over the image
    limit, or an image that does not decode; `SourceUnavailableError` when the host
    fails (network, HTTP status, protocol).
    """
    if bounded_fetch.https_url_or_none(url) is None:
        raise ImageRefusedError("the image URL is not https")
    try:
        data = fetch(
            url, timeout=TIMEOUT_SECONDS, limit=IMAGE_LIMIT_BYTES, headers=headers
        )
    except urllib.error.HTTPError as error:
        error.close()
        raise SourceUnavailableError(f"HTTP {error.code}") from None
    except ValueError:
        # bounded_fetch raises ValueError for a refused URL or a body past the limit.
        raise ImageRefusedError(
            "the image was refused or over the size limit"
        ) from None
    except (OSError, http.client.HTTPException) as error:
        raise SourceUnavailableError(type(error).__name__) from None
    return data, ta_image.probe(data)


def measure(
    fetch: Fetch,
    matched: Sequence[tuple[Candidate, MatchKind]],
    headers: Callable[[str], Mapping[str, str]],
) -> tuple[tuple[Measured, ...], tuple[str, ...]]:
    """Download each matched candidate; a failure is a note, not the end of the find.

    *headers* gives each image URL its headers. They go to image hosts, which are not
    the source's API: the caller must never return a source's Authorization (token)
    header from it.
    """
    measured: list[Measured] = []
    notes: list[str] = []
    for candidate, kind in matched:
        try:
            url = candidate.image_url
            data, info = download_image(fetch, url, headers(url))
        except ArtError as error:
            label = SOURCE_LABELS[candidate.source]
            notes.append(f"{label}: {candidate.album}: not measured ({error})")
            continue
        measured.append(Measured(candidate, kind, info, data))
    return tuple(measured), tuple(notes)
