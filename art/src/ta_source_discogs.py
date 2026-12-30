"""Discogs, asked only with the user's own token: a search, then each release.

The token travels only in the Authorization header to api.discogs.com (`bounded_fetch`
keeps headers in-origin, so an image host never sees it), and no message names it.
A release's primary image (else its first) is the candidate; its own width and height
are not trusted, since `find` measures what arrives.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Mapping
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
from ta_http import get_json
from ta_types import Candidate, Fetch, Query, Secret, SourceName, SourceUnavailableError

SEARCH_URL: Final = "https://api.discogs.com/database/search"
RELEASE_URL: Final = "https://api.discogs.com/releases/{release_id}"
#: Search results asked for, and releases then read.
_RESULTS: Final = 10
_RELEASES: Final = 3
#: Discogs suffixes a disambiguated artist name with " (n)", digits only.
_DISAMBIGUATION_SUFFIX: Final = re.compile(r" \(\d+\)$")


def _release_ids(doc: object) -> list[int]:
    """The release ids of a search reply."""
    rows = doc.get("results") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        return []
    return [
        row["id"]
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("id"), int)
        and not isinstance(row["id"], bool)
    ]


def _artist(doc: Mapping[str, object]) -> str | None:
    """The release's joined artist names, without Discogs' " (n)" suffixes."""
    artists = doc.get("artists")
    if not isinstance(artists, list) or not artists:
        return None
    names: list[str] = []
    for item in artists:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            return None
        name = item["name"]
        name = _DISAMBIGUATION_SUFFIX.sub("", name)
        join = item.get("join", "")
        names.append(name + (f" {join} " if isinstance(join, str) and join else ""))
    return "".join(names).strip()


def _image_url(doc: Mapping[str, object]) -> str | None:
    """The primary image's URL, else the first image's."""
    images = doc.get("images")
    if not isinstance(images, list):
        return None
    usable = [
        i
        for i in images
        if isinstance(i, dict) and isinstance(i.get("uri"), str) and i["uri"]
    ]
    primary = [i for i in usable if i.get("type") == "primary"]
    chosen = (primary or usable)[:1]
    return str(chosen[0]["uri"]) if chosen else None


def _candidate(doc: object) -> Candidate | None:
    """One release as a candidate, or None without a title, artist, or image."""
    if not isinstance(doc, dict) or not isinstance(doc.get("title"), str):
        return None
    artist, url = _artist(doc), _image_url(doc)
    if artist is None or url is None:
        return None
    year = doc.get("year")
    tracks = doc.get("tracklist")
    return Candidate(
        source=SourceName.DISCOGS,
        artist=artist,
        album=doc["title"],
        image_url=url,
        year=year
        if isinstance(year, int) and not isinstance(year, bool) and year > 0
        else None,
        track_count=len(tracks) if isinstance(tracks, list) else None,
    )


def search_discogs(
    query: Query, fetch: Fetch, *, headers: Mapping[str, str], token: Secret
) -> tuple[Candidate, ...]:
    """Return each found release's cover for *query*."""
    auth = {**headers, "Authorization": f"Discogs token={token.reveal()}"}
    params = {
        "type": "release",
        "artist": query.artist,
        "release_title": query.album,
        "per_page": str(_RESULTS),
    }
    doc = get_json(
        fetch,
        f"{SEARCH_URL}?{urllib.parse.urlencode(params)}",
        auth,
        SourceName.DISCOGS,
    )
    found: list[Candidate] = []
    for release_id in _release_ids(doc)[:_RELEASES]:
        try:
            release = get_json(
                fetch,
                RELEASE_URL.format(release_id=release_id),
                auth,
                SourceName.DISCOGS,
            )
        except SourceUnavailableError:
            # One release failing (a 404 on a removed one) must not lose the others;
            # only the search request itself fails the source.
            continue
        candidate = _candidate(release)
        if candidate is not None:
            found.append(candidate)
    return tuple(found)
