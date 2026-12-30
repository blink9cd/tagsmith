"""Pure ID3v2.4 frame application and opt-in track rename planning for identify.

Mutates a loaded `mutagen.id3.ID3` object in memory without touching audio bytes or
disk, and computes safe in-place track filenames using TagSmith's `[naming]` template.
"""

from __future__ import annotations

import string
from dataclasses import dataclass
from typing import Final

import ti_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ik_models
import ti_proposal
import ts_album_names
from mutagen import id3 as mid3
from ti_config import IdentifySettings
from ts_rules import Rules

_UTF8: Final = 3
_MB_UFID_OWNER: Final = "http://musicbrainz.org"
_GENERIC_COMPILATION_ARTIST: Final = "various artists"
_NAME_FIELDS: Final = frozenset({"artist", "album_artist", "album", "title", "year"})


@dataclass(frozen=True)
class FrameContext:
    """Shared release-level options threaded across per-track frame and rename helpers."""

    release: ik_models.ReleaseCandidate
    totals: dict[int, int]
    disc_count: int
    rules: Rules
    settings: IdentifySettings


def album_artist_for(ctx: FrameContext, track: ik_models.ReleaseTrack) -> str:
    """Return the resolved album artist string for *ctx* and *track*."""
    release_artist = ctx.release.artist.strip()
    if ctx.release.is_compilation:
        if (
            not release_artist
            or release_artist.casefold() == _GENERIC_COMPILATION_ARTIST
        ):
            return ctx.rules.naming.compilation_artist
        return release_artist
    return release_artist or track.artist


def _set_text(id3: mid3.ID3, fid: str, value: str, changes: list[str]) -> None:
    """Replace *fid* with UTF-8 *value* when non-empty and different."""
    if not value:
        return
    frames = id3.getall(fid)
    if frames and [str(item) for item in frames[0].text] == [value]:
        return
    id3.delall(fid)
    id3.add(mid3.Frames[fid](encoding=_UTF8, text=[value]))
    changes.append(f"{fid}: {value}")


def _set_mbids(
    id3: mid3.ID3,
    rel: ik_models.ReleaseCandidate,
    track: ik_models.ReleaseTrack,
    changes: list[str],
) -> None:
    """Write Picard's MusicBrainz `UFID` and five `TXXX` frames when non-empty."""
    ufid_key = f"UFID:{_MB_UFID_OWNER}"
    if track.recording_id:
        if not track.recording_id.isascii():
            raise ValueError(
                f"non-ASCII MusicBrainz recording ID: {track.recording_id!r}"
            )
        payload = track.recording_id.encode("ascii")
        existing = id3.get(ufid_key)
        if existing is None or bytes(existing.data) != payload:
            id3.delall(ufid_key)
            id3.add(mid3.UFID(owner=_MB_UFID_OWNER, data=payload))
            changes.append(f"{ufid_key}: {track.recording_id}")
    elif id3.get(ufid_key) is not None:
        id3.delall(ufid_key)
        changes.append(f"{ufid_key}: removed")
    for desc, value in (
        ("MusicBrainz Album Id", rel.mbid),
        ("MusicBrainz Artist Id", track.artist_id or rel.artist_id),
        ("MusicBrainz Album Artist Id", rel.album_artist_id or rel.artist_id),
        ("MusicBrainz Release Group Id", rel.release_group_id),
        ("MusicBrainz Release Track Id", track.track_id),
    ):
        if not value:
            continue
        key = f"TXXX:{desc}"
        existing = id3.get(key)
        if existing is None or [str(v) for v in existing.text] != [value]:
            id3.delall(key)
            id3.add(mid3.TXXX(encoding=_UTF8, desc=desc, text=[value]))
            changes.append(f"{key}: {value}")


def _existing_genres(id3: mid3.ID3) -> str:
    """Return all stripped non-empty `TCON` entries in *id3*, joined with ``'; '``."""
    values = [
        cleaned
        for frame in id3.getall("TCON")
        for item in frame.text
        if (cleaned := str(item).strip())
    ]
    return "; ".join(values)


def apply_release_frames(
    id3: mid3.ID3, ctx: FrameContext, track: ik_models.ReleaseTrack
) -> list[str]:
    """Mutate *id3* to ID3v2.4 release frames (leaving `TSOA`/`TSOT` untouched)."""
    rel = ctx.release
    changes: list[str] = []
    if tuple(id3.version[:2]) != (2, 4):
        orig = tuple(id3.version[:2])
        id3.update_to_v24()
        changes.append(f"ID3v{orig[0]}.{orig[1]} -> ID3v2.4")
    old_genre = _existing_genres(id3)
    disc_total = ctx.totals[track.disc_number]
    for fid, val in (
        ("TIT2", track.title),
        ("TPE1", track.artist or rel.artist),
        ("TPE2", album_artist_for(ctx, track)),
        ("TALB", rel.title),
        ("TRCK", f"{track.position}/{disc_total}"),
        ("TPOS", f"{track.disc_number}/{ctx.disc_count}"),
        ("TDRC", rel.date),
        ("TSOP", track.artist_sort),
        ("TSO2", rel.album_artist_sort),
    ):
        _set_text(id3, fid, val, changes)
    if rel.is_compilation:
        _set_text(id3, "TCMP", "1", changes)
    elif id3.getall("TCMP"):
        id3.delall("TCMP")
        changes.append("TCMP: removed")
    genre = ti_proposal.resolve_genre(old_genre, rel.genre, ctx.settings.genre_policy)
    if genre and genre != old_genre:
        _set_text(id3, "TCON", genre, changes)
    if ctx.settings.write_musicbrainz_ids:
        _set_mbids(id3, rel, track, changes)
    return changes


def planned_rename(
    current_name: str, ctx: FrameContext, track: ik_models.ReleaseTrack
) -> tuple[str | None, str | None]:
    """Return `(new_name, skip_note)` when `[consistency].rename_tracks` is true."""
    if not ctx.rules.consistency.rename_tracks:
        return None, None
    rel = ctx.release
    artist = track.artist or rel.artist
    album_artist = album_artist_for(ctx, track)
    year = rel.date[:4] if len(rel.date) >= 4 else rel.date
    fields = {
        "artist": artist,
        "album_artist": album_artist,
        "album": rel.title,
        "title": track.title,
        "year": year,
    }
    used = {
        name
        for _, name, _, _ in string.Formatter().parse(ctx.rules.naming.track_filename)
        if name in _NAME_FIELDS
    }
    fold = ctx.rules.naming.fold_typable
    if not all(
        ts_album_names.sanitize_filename_part(
            fields[k], ctx.rules.characters, fold_typable=fold
        )
        for k in used
    ):
        return None, "rename skipped: required tag field is empty"
    candidate = ts_album_names.expected_track_filename(
        track.position,
        ts_album_names.track_width(ctx.totals[track.disc_number]),
        artist,
        track.title,
        ctx.rules.characters,
        naming=ctx.rules.naming,
        album_artist=album_artist,
        album=rel.title,
        disc=track.disc_number,
        disc_total=ctx.disc_count,
        year=year,
    )
    if len(candidate.encode("utf-8")) > ts_album_names.MAX_NAME_BYTES:
        return None, f"rename skipped: {candidate} exceeds max byte length"
    return (None, None) if candidate == current_name else (candidate, None)
