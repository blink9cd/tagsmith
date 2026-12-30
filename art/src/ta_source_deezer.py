"""Deezer: an album search, taking each result's largest cover field (`cover_xl`).

Deezer's terms forbid storing its images; `art.md` says so for the person using it
and a Deezer cover is kept only as a proposal to confirm.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Mapping
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
from ta_http import get_json
from ta_types import Candidate, Fetch, Query, SourceName, SourceUnavailableError

SEARCH_URL: Final = "https://api.deezer.com/search/album"
_RESULTS: Final = 10


def _field(name: str, value: str) -> str:
    """One advanced-search field, its value's double quotes dropped."""
    return f'{name}:"{value.replace(chr(34), "")}"'


def _candidate(row: object) -> Candidate | None:
    """One result as a candidate, or None without a title, artist, or cover."""
    if not isinstance(row, dict):
        return None
    artist = row.get("artist")
    title, cover = row.get("title"), row.get("cover_xl")
    name = artist.get("name") if isinstance(artist, dict) else None
    if not (
        isinstance(title, str)
        and isinstance(name, str)
        and isinstance(cover, str)
        and cover
    ):
        return None
    tracks = row.get("nb_tracks")
    return Candidate(
        source=SourceName.DEEZER,
        artist=name,
        album=title,
        image_url=cover,
        track_count=tracks
        if isinstance(tracks, int) and not isinstance(tracks, bool)
        else None,
    )


def search_deezer(
    query: Query, fetch: Fetch, *, headers: Mapping[str, str]
) -> tuple[Candidate, ...]:
    """Return Deezer's covers for *query*; raise when Deezer answers with an error."""
    q = f"{_field('artist', query.artist)} {_field('album', query.album)}"
    url = f"{SEARCH_URL}?{urllib.parse.urlencode({'q': q, 'limit': str(_RESULTS)})}"
    doc = get_json(fetch, url, headers, SourceName.DEEZER)
    if isinstance(doc, dict) and "error" in doc:
        raise SourceUnavailableError("Deezer: the search answered with an error")
    rows = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        return ()
    return tuple(c for c in (_candidate(row) for row in rows) if c is not None)
