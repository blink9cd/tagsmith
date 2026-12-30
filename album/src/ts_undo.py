"""Lossless byte-for-byte MP3 undo via `ak_undo.run_undo_loop`.

Restores each backed-up track by verifying its current audio-payload SHA-256 matches
`TrackBefore.audio_sha256`, splicing ``[saved head] + [current audio] + [saved tail]``
into a same-directory temp file, asserting the spliced SHA-256 equals
`TrackBefore.file_sha256_before`, and atomically replacing the track.

Each track is first located (`ts_track_locator`), so a track a consistency apply
renamed, or one a crash or a hand left elsewhere in its folder, is still found.
A track away from its original `path` is restored in place under its current name and
only then moved back, so an interrupted undo leaves a file the next undo finishes. The
caller holds the album lock; nothing here prints.

Before a restore, the track where it is now is hashed against the run's recorded before
and after hashes (`ts_hashes`): one matching neither was edited since the run, so it is
left alone as that track's error and stays pending, and a later undo restores it once
the edit is reverted. A run with no hash record predates that check and is restored as
before, with `UndoReport.predates_check` set so the report says so.
"""

from __future__ import annotations

import dataclasses
import os
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_files
import ak_undo
import ts_hashes
import ts_manifest
import ts_tag_slice
from ak_undo import TrackRefusedError as TrackRefusedError
from ts_apply import name_is_taken
from ts_errors import AmbiguousTrackError
from ts_records import Manifest, ManifestTrack, RunState, TrackBefore
from ts_track_locator import Location, LocationKind, TrackLocator, file_digests

#: Temporary file suffix and reserved overhead matching `ak_files`.
_TEMP_TAG_DIGITS: Final = 32
_TEMP_SUFFIX: Final = ".tmp"
_TEMP_EXTRA: Final = len(".") + len(".") + _TEMP_TAG_DIGITS + len(_TEMP_SUFFIX)


class UndoStatus(StrEnum):
    """Per-track outcome of an undo pass."""

    UNDONE = "undone"
    UNCHANGED = "unchanged"
    ALREADY_UNDONE = "already undone"
    ERROR = "error"


@dataclass(frozen=True)
class UndoTrackResult:
    """Undo outcome for one track recorded in a run manifest.

    `note` says what undo left alone beside a restored track (a differing leftover).
    """

    path: str
    status: UndoStatus
    error: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class UndoReport:
    """Outcome of `undo_run` over the selected tracks of a run.

    `predates_check` is True for a run with no hash record, made before the
    changed-since check: its tracks were restored without it.
    """

    run_id: str
    newest: bool
    results: tuple[UndoTrackResult, ...]
    record_error: str | None = None
    interrupted: bool = False
    not_reached: tuple[str, ...] = ()
    predates_check: bool = False

    @property
    def has_errors(self) -> bool:
        """True when any track failed to restore."""
        return any(item.status is UndoStatus.ERROR for item in self.results)

    @property
    def undone_count(self) -> int:
        """Number of tracks whose bytes were restored from backup."""
        return sum(item.status is UndoStatus.UNDONE for item in self.results)

    @property
    def unchanged_count(self) -> int:
        """Number of tracks untouched by the run or already matching their pre-write SHA-256."""
        return sum(item.status is UndoStatus.UNCHANGED for item in self.results)

    @property
    def already_undone_count(self) -> int:
        """Number of backed-up tracks skipped because they were already undone."""
        return sum(item.status is UndoStatus.ALREADY_UNDONE for item in self.results)

    @property
    def error_count(self) -> int:
        """Number of tracks that errored during undo."""
        return sum(item.status is UndoStatus.ERROR for item in self.results)

    def changed_paths(self, album: Path) -> tuple[str, ...]:
        """Absolute paths of tracks rewritten on disk during this undo."""
        return tuple(
            str((album / item.path).resolve())
            for item in self.results
            if item.status is UndoStatus.UNDONE
        )


def _temp_splice_path(target: Path) -> Path:
    """Return a unique hidden temporary path beside *target* within `NAME_MAX`."""
    head = ak_files.truncate_utf8(target.name, ak_files.NAME_MAX - _TEMP_EXTRA)
    return target.with_name(f".{head}.{uuid.uuid4().hex}{_TEMP_SUFFIX}")


def _read_backup_bytes(
    run_dir: Path, rel_backup: str | None, expected_len: int, label: str
) -> bytes:
    """Read raw backed-up tag bytes from *run_dir* and assert exact byte length."""
    if rel_backup is None:
        return b""
    backup_path = ak_files.inside_run_folder(run_dir, rel_backup)
    data = ak_files.read_regular(backup_path, expected_len + 1, follow=False)
    if len(data) != expected_len:
        raise TrackRefusedError(
            f"{label} backup length mismatch: expected {expected_len}, got {len(data)}"
        )
    return data


def _sync_folder_note(folder: Path) -> str | None:
    """Sync *folder*, returning a note on `OSError` instead of failing a completed write."""
    try:
        ak_files.sync_folder(folder)
    except OSError as error:
        return f"folder sync failed: {error}"
    return None


def _join_notes(*notes: str | None) -> str | None:
    """Join non-empty notes with ``; ``, or return None when all are empty."""
    kept = [note for note in notes if note]
    return "; ".join(kept) if kept else None


def _restore_bytes(
    target: Path, run_dir: Path, before: TrackBefore, rel: str
) -> tuple[bool, str | None]:
    """Splice saved tags onto *target*'s audio stream; return ``(changed, note)``."""
    current = ts_tag_slice.slice_mp3(target)
    if current.file_sha256 == before.file_sha256_before:
        return False, None
    if current.audio_sha256 != before.audio_sha256:
        raise TrackRefusedError(
            f"{rel}: audio payload changed since backup; refusing undo"
        )
    head = _read_backup_bytes(run_dir, before.head_backup, before.head_len, "head")
    tail = _read_backup_bytes(run_dir, before.tail_backup, before.tail_len, "tail")
    temp_path = _temp_splice_path(target)
    try:
        restored_sha = ts_tag_slice.splice_mp3(target, current, head, tail, temp_path)
        if restored_sha != before.file_sha256_before:
            raise TrackRefusedError(
                f"{rel}: restored bytes did not match pre-write SHA-256"
            )
        os.replace(temp_path, target)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return True, _sync_folder_note(target.parent)


def _move_back(
    album: Path, run_dir: Path, entry: ManifestTrack, rel: str
) -> UndoTrackResult:
    """Restore the track at *rel* in place, then move it back to `entry.path`.

    Refuses when another file now holds the original name. Always `UNDONE`: even
    with its bytes already restored, the track moves.
    """
    assert entry.before is not None  # guaranteed by is_track_undone hook
    current = album / rel
    original = album / entry.path
    if name_is_taken(original, current):
        raise TrackRefusedError(
            f"{entry.path} exists again; refusing to move {rel} over it"
        )
    _changed, restore_note = _restore_bytes(current, run_dir, entry.before, rel)
    if name_is_taken(original, current):
        raise TrackRefusedError(
            f"{entry.path} exists again; refusing to move {rel} over it"
        )
    os.replace(current, original)
    move_note = _sync_folder_note(original.parent)
    return UndoTrackResult(
        entry.path, UndoStatus.UNDONE, note=_join_notes(restore_note, move_note)
    )


def _settle_leftover(
    album: Path, entry: ManifestTrack, location: Location
) -> UndoTrackResult:
    """Finish an already restored track: tidy the file still at its renamed path.

    An identical copy is removed; anything else stays and is noted.
    """
    assert entry.before is not None  # guaranteed by is_track_undone hook
    original = album / entry.path
    note = None
    if location.leftover is not None:
        leftover = album / location.leftover
        digests = file_digests(leftover)
        if digests is not None and digests[0] == entry.before.file_sha256_before:
            leftover.unlink()
        else:
            note = f"left {location.leftover} in place: it differs from the track"
        note = _join_notes(note, _sync_folder_note(original.parent))
    return UndoTrackResult(entry.path, UndoStatus.UNDONE, note=note)


def _restore_located(
    album: Path, run_dir: Path, entry: ManifestTrack, location: Location
) -> UndoTrackResult:
    """Restore one backed-up track from where *location* says it is."""
    assert entry.before is not None  # guaranteed by is_track_undone hook
    if location.kind in {LocationKind.RENAMED, LocationKind.FOUND}:
        return _move_back(album, run_dir, entry, location.rel)
    if location.kind is LocationKind.RESTORED:
        return _settle_leftover(album, entry, location)
    if location.kind is LocationKind.AMBIGUOUS:
        named = ", ".join(location.candidates)
        raise TrackRefusedError(
            f"{entry.path}: more than one file could hold its audio ({named}); "
            "refusing to guess"
        )
    changed, note = _restore_bytes(
        album / entry.path, run_dir, entry.before, entry.path
    )
    status = UndoStatus.UNDONE if changed else UndoStatus.UNCHANGED
    return UndoTrackResult(entry.path, status, note=note)


def _already_undone(entry: ManifestTrack) -> UndoTrackResult:
    """Build the no-op result for an already-undone or clean track."""
    status = UndoStatus.UNCHANGED if entry.before is None else UndoStatus.ALREADY_UNDONE
    return UndoTrackResult(entry.path, status)


def _error_result(entry: ManifestTrack, error: Exception) -> UndoTrackResult:
    """Build an error result for one failed track restore."""
    return UndoTrackResult(
        entry.path, UndoStatus.ERROR, str(error) or type(error).__name__
    )


def _is_error(result: UndoTrackResult) -> bool:
    """True when *result* is an undo error."""
    return result.status is UndoStatus.ERROR


def _record_result(
    manifest: Manifest, index: int, _result: UndoTrackResult
) -> Manifest:
    """Return *manifest* with track *index* marked undone."""
    tracks = list(manifest.tracks)
    tracks[index] = dataclasses.replace(tracks[index], undone=True)
    return dataclasses.replace(manifest, tracks=tuple(tracks))


def _mark_undone(manifest: Manifest) -> Manifest:
    """Return *manifest* marked `RunState.UNDONE`."""
    return dataclasses.replace(manifest, state=RunState.UNDONE)


def _write_manifest(run_dir: Path, manifest: Manifest) -> None:
    """Write *manifest* through `ts_manifest`."""
    ts_manifest.write_manifest(run_dir, manifest)


def _refuse_if_changed(
    album: Path, entry: ManifestTrack, rel: str, after: dict[str, str] | None
) -> None:
    """Refuse *entry* when its file at *rel* was changed since the run.

    *after* is the run's hash record; None (a run from before the check) refuses
    nothing. A track whose after hash is not in the record is judged against its
    before hash alone, so a written one is held: the safe direction. A track whose
    audio changed is left to `_restore_bytes`, which refuses it by that cause.
    """
    assert entry.before is not None  # guaranteed by is_track_undone hook
    if after is None:
        return
    held = ts_hashes.changed_since(
        album / rel,
        entry.before.file_sha256_before,
        after.get(entry.path),
        audio=entry.before.audio_sha256,
    )
    if held is not None:
        raise TrackRefusedError(f"{entry.path}: {held}")


def _hooks(
    locator: TrackLocator, after: dict[str, str] | None
) -> ak_undo.UndoHooks[Manifest, ManifestTrack, UndoTrackResult]:
    """Build one run's undo hooks, checking each track where *locator* finds it.

    *after* is the run's hash record (`ts_hashes.read_record`).
    """

    def restore(album: Path, run_dir: Path, entry: ManifestTrack) -> UndoTrackResult:
        """Restore *entry* from its located place, unless it changed since the run."""
        # Hashed where it is now: a renamed track is judged under its new name, so a
        # rename plus a retag is held, not restored over.
        _refuse_if_changed(album, entry, locator.rel_of(entry), after)
        return _restore_located(album, run_dir, entry, locator.locate(entry))

    return ak_undo.UndoHooks(
        tracks=lambda m: m.tracks,
        track_path=locator.rel_of,
        is_track_undone=lambda t: t.undone or t.before is None,
        restore_track=restore,
        already_undone_result=_already_undone,
        error_result=_error_result,
        is_error_result=_is_error,
        record_result=_record_result,
        mark_run_undone=_mark_undone,
        write_manifest=_write_manifest,
    )


def resolve_track(
    locator: TrackLocator, entries: Sequence[ManifestTrack], track: str | None
) -> str | None:
    """Return the located path of the one entry *track* names.

    *track* may be an entry's original `path` or where it is now (`rel_of`). A name
    no entry answers to is returned unchanged, so `ak_undo` refuses it as not in the
    run; one that answers to two entries raises `AmbiguousTrackError`, since undoing
    either would be a guess.
    """
    if track is None:
        return None
    chosen = [e for e in entries if track in {e.path, locator.rel_of(e)}]
    if not chosen:
        return track
    located = locator.rel_of(chosen[0])
    sharing = [e for e in entries if locator.rel_of(e) == located]
    if len(chosen) > 1 or len(sharing) > 1:
        raise AmbiguousTrackError(
            f"--track {track} names more than one track of this run; refusing to guess"
        )
    return located


def undo_run(
    album: Path,
    run_dir: Path,
    manifest: Manifest,
    *,
    newest: bool,
    track: str | None = None,
) -> UndoReport:
    """Restore *album*, or its *track*, from *run_dir* and *manifest*.

    *track* names a track by its original path or by where it is now (its renamed
    name, for a renamed track; see `resolve_track`). A track changed since the run is
    left alone (see the module docstring). Delegates selection, refusal guards,
    deferred interrupts, and incremental manifest writes to `ak_undo.run_undo_loop`.
    The caller holds the album lock.
    """
    locator = TrackLocator(album, manifest.tracks)
    after = ts_hashes.read_record(run_dir)
    report = ak_undo.run_undo_loop(
        album,
        run_dir,
        manifest,
        run_id=manifest.run_id,
        hooks=_hooks(locator, after),
        track=resolve_track(locator, manifest.tracks, track),
    )
    return UndoReport(
        run_id=manifest.run_id,
        newest=newest,
        results=report.results,
        record_error=report.record_error,
        interrupted=report.interrupted,
        not_reached=report.not_reached,
        predates_check=after is None,
    )
