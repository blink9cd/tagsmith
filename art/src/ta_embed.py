"""Write one track's pictures: exactly the planned APIC frames, every other frame kept.

The track is copied to a hidden temporary file beside it, its APIC frames replaced,
the audio hash checked against the backup's, and the pictures read back, all before
the atomic replace; after the replace the pictures are read back once more. A
mismatch before the replace leaves the original untouched; one after it raises, so the
caller records the track as an error and `--mode undo` restores it from its backup.
The ID3 version is kept as found (2.3 stays 2.3); a track with no tag gets a 2.4 tag.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_files
import ts_apply
import ts_changes
import ts_inflate
from mutagen.id3 import APIC, ID3, Encoding, ID3NoHeaderError
from ta_types import FRONT_COVER, PictureReadBackError
from ts_records import OutcomeStatus, TrackBefore, TrackOutcome

_V23: Final = 3
_V24: Final = 4


@dataclass(frozen=True)
class NewPicture:
    """One APIC frame to write."""

    mime: str
    data: bytes = field(repr=False)
    picture_type: int = FRONT_COVER
    description: str = ""


@dataclass(frozen=True)
class TrackArtWrite:
    """A track's complete planned picture list, and the changes it records."""

    rel_path: str
    pictures: tuple[NewPicture, ...]
    changes: tuple[str, ...]


def read_pictures(path: Path) -> tuple[tuple[int, str, str, bytes], ...]:
    """Return *path*'s APIC frames as (type, mime, description, data), in tag order."""
    ts_inflate.install()
    try:
        id3 = ID3(path, translate=False, load_v1=False)
    except ID3NoHeaderError:
        return ()
    return tuple((f.type, f.mime, f.desc, bytes(f.data)) for f in id3.getall("APIC"))


def _expected(write: TrackArtWrite) -> tuple[tuple[int, str, str, bytes], ...]:
    """What `read_pictures` must return once *write* is on disk."""
    return tuple(
        (p.picture_type, p.mime, p.description, p.data) for p in write.pictures
    )


def _confirm(path: Path, write: TrackArtWrite, name: str) -> None:
    """Raise `PictureReadBackError` unless *path*'s pictures are exactly *write*'s."""
    if read_pictures(path) != _expected(write):
        raise PictureReadBackError(
            f"{name}: the pictures read back differ from those written"
        )


def _refuse_duplicate_descriptions(write: TrackArtWrite) -> None:
    """Refuse two alike: mutagen keys APIC frames by description, so one would win."""
    descriptions = [p.description for p in write.pictures]
    if len(descriptions) != len(set(descriptions)):
        raise ValueError(f"{write.rel_path}: two pictures share one description")


def embed_track(
    path: Path,
    write: TrackArtWrite,
    before: TrackBefore,
    before_replace: Callable[[Path], None] | None = None,
) -> TrackOutcome:
    """Replace *path*'s APIC frames with *write*'s, confirmed on both sides of it.

    *before_replace*, when given, is called with the confirmed temporary file just
    before the atomic replace, so a caller can record the new bytes' hash while the
    track still holds its old ones. Whatever it raises leaves the track untouched.
    """
    _refuse_duplicate_descriptions(write)
    ts_inflate.install()
    temp = ts_apply.temp_copy_path(path)
    try:
        ts_apply.copy_to_temp(path, temp)
        id3 = ts_apply.load_tag(temp, path.name, allow_missing=True)
        version = _V23 if id3.version[1] == _V23 else _V24
        id3.delall("APIC")
        for picture in write.pictures:
            id3.add(
                APIC(
                    encoding=Encoding.UTF8,
                    mime=picture.mime,
                    type=picture.picture_type,
                    desc=picture.description,
                    data=picture.data,
                )
            )
        id3.save(temp, v2_version=version, v23_sep=None)
        ts_apply.fsync_file(temp)
        ts_apply.verify_audio(temp, before, path.name)
        _confirm(temp, write, path.name)
        if before_replace is not None:
            before_replace(temp)
        os.replace(temp, path)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
    ak_files.sync_folder(path.parent)
    _confirm(path, write, path.name)
    return TrackOutcome(
        status=OutcomeStatus.CHANGED,
        consistency_changes=write.changes,
        changes=ts_changes.format_art_changes(write.changes),
    )
