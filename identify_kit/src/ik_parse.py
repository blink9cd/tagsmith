"""Pure MusicBrainz JSON parsing helpers for `identify_kit`.

Extracts display artist credits, primary artist MBID and sort name, top genre by
vote count, release-group compilation status, media formats, and tracklists with
Picard-compatible IDs.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from typing import Final

from ik_models import ReleaseCandidate, ReleaseTrack

#: Canonical MusicBrainz MBID for the Various Artists special artist entity.
VARIOUS_ARTISTS_MBID: Final[str] = "89ad4ac3-39f7-470e-963a-56509c546377"


def _clean_lower_id(raw: object) -> str:
    """Return a stripped lowercase ID string, or ``""`` when absent/blank."""
    if isinstance(raw, str) and raw.strip():
        return raw.strip().lower()
    return ""


def format_artist_credit(raw_credit: object) -> str:
    """Join a MusicBrainz ``artist-credit`` list into a display artist string."""
    if not isinstance(raw_credit, list):
        return ""
    parts: list[str] = []
    for item in raw_credit:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        if not isinstance(name, str):
            artist_obj = item.get("artist")
            name = artist_obj.get("name") if isinstance(artist_obj, dict) else None
        if isinstance(name, str) and name:
            parts.append(name)
            joinphrase = item.get("joinphrase")
            if isinstance(joinphrase, str) and joinphrase:
                parts.append(joinphrase)
    return "".join(parts).strip()


def extract_primary_artist(raw_credit: object) -> tuple[str, str]:
    """Return `(artist_id, artist_sort)` from the first artist in *raw_credit*."""
    if not isinstance(raw_credit, list):
        return "", ""
    for item in raw_credit:
        if not isinstance(item, dict):
            continue
        artist_obj = item.get("artist")
        if not isinstance(artist_obj, dict):
            continue
        artist_id = _clean_lower_id(artist_obj.get("id"))
        sort_raw = artist_obj.get("sort-name")
        artist_sort = sort_raw.strip() if isinstance(sort_raw, str) else ""
        return artist_id, artist_sort
    return "", ""


def extract_top_genre(raw_genres: object) -> str:
    """Pick the top genre name by `(-count, name.lower())`, or ``""`` if none."""
    if not isinstance(raw_genres, list):
        return ""
    ranked: list[tuple[int, str, str]] = []
    for item in raw_genres:
        if not isinstance(item, dict):
            continue
        name_raw = item.get("name")
        count_raw = item.get("count")
        if not isinstance(name_raw, str) or not name_raw.strip():
            continue
        if isinstance(count_raw, bool) or not isinstance(count_raw, int):
            continue
        name = name_raw.strip()
        ranked.append((-count_raw, name.lower(), name))
    if not ranked:
        return ""
    ranked.sort()
    return ranked[0][2]


def extract_release_group(raw_rg: object) -> tuple[str, bool, str]:
    """Return `(release_group_id, is_compilation, top_genre)` from a release-group."""
    if not isinstance(raw_rg, Mapping):
        return "", False, ""
    rg_id = _clean_lower_id(raw_rg.get("id"))
    secondary = raw_rg.get("secondary-types")
    is_comp = isinstance(secondary, list) and any(
        isinstance(entry, str) and entry.strip().lower() == "compilation"
        for entry in secondary
    )
    rg_genre = extract_top_genre(raw_rg.get("genres"))
    return rg_id, is_comp, rg_genre


def ms_to_seconds(raw: object) -> float | None:
    """Convert a MusicBrainz millisecond integer/float length to seconds."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        val = float(raw)
    except OverflowError:
        return None
    if not math.isfinite(val) or val <= 0.0:
        return None
    return val / 1000.0


def _parse_single_track(
    item: Mapping[str, object],
    *,
    disc_num: int,
    fallback_pos: int,
    fallback_artist: str,
    album_artist_id: str,
    album_artist_sort: str,
    parse_mbid_fn: Callable[[str], str] | None,
) -> ReleaseTrack:
    """Parse one MusicBrainz track object into a `ReleaseTrack`."""
    t_pos = item.get("position")
    position = (
        t_pos
        if isinstance(t_pos, int) and not isinstance(t_pos, bool)
        else fallback_pos
    )
    title = item.get("title")
    rec = item.get("recording")
    rec_dict = rec if isinstance(rec, dict) else {}
    rec_id = _clean_lower_id(rec_dict.get("id"))
    raw_tid = _clean_lower_id(item.get("id"))
    if raw_tid and parse_mbid_fn is not None:
        try:
            track_id = parse_mbid_fn(raw_tid)
        except ValueError:
            track_id = ""
    else:
        track_id = raw_tid
    dur = ms_to_seconds(item.get("length"))
    if dur is None:
        dur = ms_to_seconds(rec_dict.get("length"))
    item_credit = item.get("artist-credit")
    t_artist = format_artist_credit(item_credit) or fallback_artist
    t_artist_id, t_artist_sort = extract_primary_artist(item_credit)
    if not t_artist_id and not t_artist_sort:
        t_artist_id, t_artist_sort = album_artist_id, album_artist_sort
    return ReleaseTrack(
        position=position,
        disc_number=disc_num,
        title=title if isinstance(title, str) else "",
        artist=t_artist,
        duration_seconds=dur,
        recording_id=rec_id,
        track_id=track_id,
        artist_id=t_artist_id,
        artist_sort=t_artist_sort,
    )


def parse_release_tracks(
    media_list: object,
    fallback_artist: str,
    *,
    album_artist_id: str = "",
    album_artist_sort: str = "",
    parse_mbid_fn: Callable[[str], str] | None = None,
) -> tuple[tuple[ReleaseTrack, ...], str, int, int]:
    """Extract tracks, primary format, disc count, and total track count from media."""
    if not isinstance(media_list, list):
        return (), "", 1, 0
    tracks: list[ReleaseTrack] = []
    formats: list[str] = []
    total_tracks = 0
    disc_count = 0
    for medium in media_list:
        if not isinstance(medium, dict):
            continue
        disc_count += 1
        fmt = medium.get("format")
        if isinstance(fmt, str) and fmt and fmt not in formats:
            formats.append(fmt)
        raw_tc = medium.get("track-count")
        if isinstance(raw_tc, int) and not isinstance(raw_tc, bool) and raw_tc > 0:
            total_tracks += raw_tc
        raw_pos = medium.get("position")
        disc_num = (
            raw_pos
            if isinstance(raw_pos, int) and not isinstance(raw_pos, bool)
            else disc_count
        )
        raw_tracks = medium.get("tracks")
        if not isinstance(raw_tracks, list):
            continue
        medium_track_idx = 0
        for item in raw_tracks:
            if not isinstance(item, dict):
                continue
            medium_track_idx += 1
            tracks.append(
                _parse_single_track(
                    item,
                    disc_num=disc_num,
                    fallback_pos=medium_track_idx,
                    fallback_artist=fallback_artist,
                    album_artist_id=album_artist_id,
                    album_artist_sort=album_artist_sort,
                    parse_mbid_fn=parse_mbid_fn,
                )
            )
    if total_tracks == 0 and tracks:
        total_tracks = len(tracks)
    return tuple(tracks), " + ".join(formats), max(disc_count, 1), total_tracks


def parse_release_object(
    raw: Mapping[str, object],
    *,
    parse_mbid_fn: Callable[[str], str],
) -> ReleaseCandidate | None:
    """Parse one MusicBrainz release JSON object into a `ReleaseCandidate`."""
    mbid_raw = raw.get("id")
    if not isinstance(mbid_raw, str):
        return None
    try:
        mbid = parse_mbid_fn(mbid_raw)
    except ValueError:
        return None
    title_raw = raw.get("title")
    title = title_raw if isinstance(title_raw, str) else ""
    release_credit = raw.get("artist-credit")
    artist = format_artist_credit(release_credit)
    album_artist_id, album_artist_sort = extract_primary_artist(release_credit)
    rg_id, is_comp_rg, rg_genre = extract_release_group(raw.get("release-group"))
    genre = extract_top_genre(raw.get("genres")) or rg_genre
    is_compilation = is_comp_rg or album_artist_id == VARIOUS_ARTISTS_MBID
    date_raw = raw.get("date")
    country_raw = raw.get("country")
    status_raw = raw.get("status")
    tracks, media_format, disc_count, track_count = parse_release_tracks(
        raw.get("media"),
        artist,
        album_artist_id=album_artist_id,
        album_artist_sort=album_artist_sort,
        parse_mbid_fn=parse_mbid_fn,
    )
    return ReleaseCandidate(
        mbid=mbid,
        title=title,
        artist=artist,
        date=date_raw if isinstance(date_raw, str) else "",
        country=country_raw if isinstance(country_raw, str) else "",
        media_format=media_format,
        status=status_raw if isinstance(status_raw, str) else "",
        track_count=track_count,
        disc_count=disc_count,
        tracks=tracks,
        release_group_id=rg_id,
        artist_id=album_artist_id,
        album_artist_id=album_artist_id,
        album_artist_sort=album_artist_sort,
        genre=genre,
        is_compilation=is_compilation,
    )
