"""Manifest and per-track outcome records for tagsmith album runs.

Defines `Manifest` (schema 1), `ManifestTrack`, `TrackBefore`, `TrackOutcome`,
`CharChange`, and `OutcomeStatus`, aligned with `album_kit`'s `RunState` and
`MANIFEST_NAME` conventions. Pure: no I/O, no printing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
from ak_prune import RunState as RunState
from ak_run_folders import MANIFEST_NAME as MANIFEST_NAME
from ts_errors import ManifestSchemaError, TrackNotInRunError
from ts_layout import is_mp3_name as is_mp3_name

#: The manifest schema version this code reads and writes.
MANIFEST_SCHEMA: Final = 1


class OutcomeStatus(StrEnum):
    """Per-track apply disposition recorded in a manifest's `after` block."""

    CHANGED = "changed"
    UNCHANGED = "unchanged"
    ERROR = "error"


@dataclass(frozen=True)
class CharChange:
    """One folded text-frame value recorded in a track's apply outcome."""

    frame_key: str
    before: str
    after: str


@dataclass(frozen=True)
class TrackBefore:
    """Raw pre-write tag backup metadata used for lossless byte-for-byte undo."""

    file_sha256_before: str
    audio_sha256: str
    head_len: int
    tail_len: int
    head_backup: str | None = None
    tail_backup: str | None = None


@dataclass(frozen=True)
class TrackOutcome:
    """The manifest's `after` block recording what an apply run did to one track.

    `consistency_changes` describes each Entry 1B write (frame updates, the ID3v2.4
    standardization, tail filtering, and a rename or refused rename); Entry 1A
    manifests lack it, so it defaults to empty. `changes` words every change this
    outcome records in plain English (`ts_changes`), for a reader such as the Dock
    window; manifests written before it existed lack it, so it defaults to empty.
    """

    status: OutcomeStatus
    removed_frames: tuple[str, ...] = ()
    char_changes: tuple[CharChange, ...] = ()
    error: str | None = None
    consistency_changes: tuple[str, ...] = ()
    changes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ManifestTrack:
    """One track's record inside a run manifest.

    `path` is where the track was before the run, and where undo puts it back;
    `renamed_to` is the album-relative path an opt-in rename moved it to (None when
    it was not renamed, as in every Entry 1A manifest).
    """

    path: str
    before: TrackBefore | None
    after: TrackOutcome | None = None
    undone: bool = False
    renamed_to: str | None = None


@dataclass(frozen=True)
class MediaPair:
    """A run's cover snapshots: paths relative to its run folder (None: no cover)."""

    before: str | None = None
    after: str | None = None


@dataclass(frozen=True)
class Manifest:
    """A run's `manifest.json`. Paths are album-relative, so *album* is always ``.``.

    `notes` holds plain-English lines for changes that touch no one track, such as a
    sidecar written alone. `media` is the cover before and after the run, and
    `undo_media` the cover before and after its undo; None means none was recorded,
    which a pair of two None paths (no cover on either side) is not.
    """

    run_id: str
    state: RunState
    rules_digest: str
    tracks: tuple[ManifestTrack, ...]
    album: str = "."
    schema: int = field(default=MANIFEST_SCHEMA)
    notes: tuple[str, ...] = ()
    media: MediaPair | None = None
    undo_media: MediaPair | None = None

    def __post_init__(self) -> None:
        """Refuse any manifest schema version other than `MANIFEST_SCHEMA`."""
        if self.schema != MANIFEST_SCHEMA:
            raise ManifestSchemaError(f"unknown manifest schema: {self.schema!r}")

    def selected(self, track: str | None) -> tuple[ManifestTrack, ...]:
        """Return every track in manifest order, or the single track matching *track*.

        Raises `TrackNotInRunError` when *track* is not listed in this run.
        """
        if track is None:
            return self.tracks
        chosen = tuple(entry for entry in self.tracks if entry.path == track)
        if not chosen:
            raise TrackNotInRunError(f"{track} is not a track of run {self.run_id}")
        return chosen
