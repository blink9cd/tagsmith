"""Apple: the iTunes Search API, through `cover_art.artwork_url`'s verified matching.

`artwork_url` already checks the album it finds is the one asked for, so its candidate
carries the query's own names (never marked as another edition). The cover is asked for
at `max_px` as JPEG; Apple serves at most its source scan, so `find` measures what
arrives rather than trusting the size asked for.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import cover_art
from ta_types import (
    JSON_LIMIT_BYTES,
    Candidate,
    Fetch,
    Query,
    SourceName,
    SourceUnavailableError,
)

#: `AlbumRef.added` is not used by `artwork_url`'s matching; a fixed date fills it.
_UNUSED_ADDED: Final = dt.date(1970, 1, 1)


def search_apple(
    query: Query, fetch: Fetch, *, headers: Mapping[str, str], max_px: int
) -> tuple[Candidate, ...]:
    """Return Apple's cover for *query*, or ``()``; raise when Apple was not heard."""

    def fetcher(url: str, timeout: float) -> bytes:
        return fetch(url, timeout=timeout, limit=JSON_LIMIT_BYTES, headers=headers)

    ref = cover_art.AlbumRef(
        artist=query.artist, album=query.album, added=_UNUSED_ADDED
    )
    match = cover_art.artwork_url(
        ref,
        fetch=fetcher,
        width=max_px,
        image_format="jpg",
        year=query.year,
        tracks=query.track_count,
    )
    if match.url is None:
        if match.reason == cover_art.MISS_LOOKUP_FAILED:
            raise SourceUnavailableError("Apple: the iTunes Search API was not heard")
        return ()
    return (
        Candidate(
            source=SourceName.APPLE,
            artist=query.artist,
            album=query.album,
            image_url=match.url,
            year=match.year,
        ),
    )
