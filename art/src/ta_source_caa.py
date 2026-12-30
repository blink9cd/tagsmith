"""The Cover Art Archive: a MusicBrainz release search, then each release's front cover.

Only the album and artist go into the Lucene query; year and track count come back on
each release for ranking. The front-cover URL redirects to the full-size image, which
`find` downloads and measures. MusicBrainz asks for one request a second, which the
shared `Pacer` keeps across a sweep.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
from ta_http import get_json
from ta_types import Candidate, Fetch, Query, SourceName

SEARCH_URL: Final = "https://musicbrainz.org/ws/2/release/"
FRONT_URL: Final = "https://coverartarchive.org/release/{mbid}/front"
#: Releases asked for per search.
_RESULTS: Final = 10
#: Characters Lucene's query syntax gives meaning to, each escaped with a backslash.
LUCENE_SPECIAL: Final = frozenset('+-&|!(){}[]^"~*?:\\/')
_MBID: Final = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)
_YEAR: Final = re.compile(r"^(\d{4})")


# fuzz-target
def lucene_phrase(text: str) -> str:
    """Return *text* as one quoted Lucene phrase, every special character escaped."""
    escaped = "".join(f"\\{char}" if char in LUCENE_SPECIAL else char for char in text)
    return f'"{escaped}"'


def search_url(query: Query) -> str:
    """The release search for *query*'s album and artist (nothing else is sent)."""
    lucene = (
        f"release:{lucene_phrase(query.album)} AND artist:{lucene_phrase(query.artist)}"
    )
    params = {"query": lucene, "fmt": "json", "limit": str(_RESULTS)}
    return f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"


def _credit(raw: object) -> str | None:
    """Join an `artist-credit` list into one name, or None when malformed or empty."""
    if not isinstance(raw, list) or not raw:
        return None
    parts: list[str] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            return None
        joiner = item.get("joinphrase", "")
        parts.append(item["name"] + (joiner if isinstance(joiner, str) else ""))
    return "".join(parts).strip()


def _release(row: object) -> Candidate | None:
    """One release row as a front-cover candidate, or None when malformed or empty."""
    if not isinstance(row, dict):
        return None
    mbid, title = row.get("id"), row.get("title")
    artist = _credit(row.get("artist-credit"))
    if (
        not isinstance(mbid, str)
        or not _MBID.fullmatch(mbid)
        or not isinstance(title, str)
    ):
        return None
    if artist is None:
        return None
    date = row.get("date")
    year_match = _YEAR.match(date) if isinstance(date, str) else None
    count = row.get("track-count")
    return Candidate(
        source=SourceName.CAA,
        artist=artist,
        album=title,
        image_url=FRONT_URL.format(mbid=mbid),
        year=int(year_match.group(1)) if year_match else None,
        track_count=count
        if isinstance(count, int) and not isinstance(count, bool)
        else None,
    )


def parse_releases(doc: object) -> tuple[Candidate, ...]:
    """Every well-formed release in a search reply, malformed rows skipped."""
    rows = doc.get("releases") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        return ()
    return tuple(c for c in (_release(row) for row in rows) if c is not None)


def search_caa(
    query: Query, fetch: Fetch, *, headers: Mapping[str, str]
) -> tuple[Candidate, ...]:
    """Return a front-cover candidate per release MusicBrainz finds for *query*."""
    return parse_releases(get_json(fetch, search_url(query), headers, SourceName.CAA))
