"""Read what an album's art is: each track's pictures, the sidecars, the query tags.

Pictures come through `ta_embed.read_pictures`, the same reader a write is confirmed
with. Sidecars are found at the album's top level by name, case-insensitively
(`folder.jpg`, `Folder.JPG`, `folder.png`). The query tags are the first track's that
names an album: album artist (`TPE2`, else `TPE1`), album (`TALB`), year (`TDRC`).
Nothing here writes, and a track that cannot be read is recorded, not fatal.
"""

from __future__ import annotations

import os
import re
import struct
from pathlib import Path
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_album
import ak_files
import ta_embed
import ts_inflate
from mutagen import MutagenError
from mutagen.id3 import ID3, ID3NoHeaderError
from ta_layout import ART_LAYOUT
from ta_types import (
    IMAGE_LIMIT_BYTES,
    AlbumArt,
    AlbumTags,
    Picture,
    Sidecar,
    TrackArt,
)

#: What a malformed tag can raise besides mutagen's own errors: its frame parsers use
#: `struct` and indexing, so a short or garbled frame surfaces as one of these.
_TAG_ERRORS: Final = (
    MutagenError,
    OSError,
    ValueError,
    struct.error,
    IndexError,
    KeyError,
    TypeError,
    AttributeError,
)
SIDECAR_EXTENSIONS: Final = (".jpg", ".jpeg", ".png")
_YEAR: Final = re.compile(r"^(\d{4})")


def sidecar_names(stem: str) -> frozenset[str]:
    """The lower-case sidecar names for *stem*."""
    return frozenset(f"{stem.lower()}{ext}" for ext in SIDECAR_EXTENSIONS)


#: What reading a parsed frame's text can raise when the frame is malformed.
_FRAME_ERRORS: Final = (AttributeError, TypeError, IndexError)


def _text(id3: ID3, frame: str) -> str:
    """The first text of *frame*, stripped, or an empty string.

    A frame whose text is malformed reads as empty: the query loses that tag, and the
    track's pictures are still read.
    """
    frames = id3.getall(frame)
    try:
        return str(frames[0].text[0]).strip() if frames and frames[0].text else ""
    except _FRAME_ERRORS:
        return ""


def _tags(id3: ID3) -> AlbumTags | None:
    """The query tags in *id3*, or None when it names no album."""
    album = _text(id3, "TALB")
    if not album:
        return None
    match = _YEAR.match(_text(id3, "TDRC"))
    artist = _text(id3, "TPE2") or _text(id3, "TPE1")
    return AlbumTags(artist, album, int(match.group(1)) if match else None, 0)


def read_track(album: Path, path: Path) -> tuple[TrackArt, AlbumTags | None]:
    """One track's pictures and tags; a tag that cannot be read becomes `error`."""
    rel = ak_album.album_relative(album, path)
    ts_inflate.install()
    # Only mutagen's reads are guarded here; tagsmith's own reading of the parsed
    # frames (`_tags`) guards its frame access itself, so a bug of ours is not hidden.
    try:
        raw = ta_embed.read_pictures(path)
        try:
            id3: ID3 | None = ID3(path, translate=False, load_v1=False)
        except ID3NoHeaderError:
            id3 = None
    except _TAG_ERRORS as error:
        return TrackArt(rel, (), f"{type(error).__name__}: {error}"), None
    tags = None if id3 is None else _tags(id3)
    pictures = tuple(Picture(kind, mime, desc, data) for kind, mime, desc, data in raw)
    return TrackArt(rel, pictures), tags


def read_sidecar(path: Path) -> bytes | None:
    """The sidecar's bytes, or None when it is a link, unreadable, or over the limit."""
    try:
        data = ak_files.read_regular(path, IMAGE_LIMIT_BYTES + 1, follow=False)
    except OSError:
        return None
    return data if len(data) <= IMAGE_LIMIT_BYTES else None


def _sidecars(album: Path, stem: str) -> tuple[tuple[Sidecar, ...], tuple[str, ...]]:
    """The album's top-level sidecars named for *stem*, and those it cannot use.

    A sidecar that is a link, cannot be read, or is over the size limit is named
    apart, so scan reports it as such and never as missing: a later write must not
    replace a file or link the owner put there.
    """
    wanted = sidecar_names(stem)
    found: list[Sidecar] = []
    unusable: list[str] = []
    for name in sorted(os.listdir(album)):
        if name.lower() not in wanted:
            continue
        data = read_sidecar(album / name)
        if data is None:
            unusable.append(name)
        else:
            found.append(Sidecar(name, data))
    return tuple(found), tuple(unusable)


def read_album(album: Path, sidecar_stem: str) -> AlbumArt:
    """Read *album*'s art; raise `AlbumUnusableError` when it holds no tracks."""
    resolved = ak_album.resolve_album(album)
    found = ak_album.discover_tracks(resolved, ART_LAYOUT)
    tracks: list[TrackArt] = []
    first: AlbumTags | None = None
    for path in found.tracks:
        track, tags = read_track(resolved, path)
        tracks.append(track)
        first = first or tags
    base = first or AlbumTags("", "", None, 0)
    tags = AlbumTags(base.album_artist, base.album, base.year, len(tracks))
    sidecars, unusable = _sidecars(resolved, sidecar_stem)
    return AlbumArt(resolved, tuple(tracks), sidecars, tags, unusable)
