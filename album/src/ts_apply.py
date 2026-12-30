"""Atomic MP3 tag application with audio-payload SHA-256 verification.

Applies a `TrackPlan` to a same-directory temporary copy of the MP3 via `mutagen`,
re-slices the modified copy to prove `audio_sha256` is bit-for-bit unchanged (raising
`AudioChangedError` and removing every temp file on any mismatch), and atomically swaps
it into place with `os.replace` + `ak_files.sync_folder`.

A consistency plan (`TrackPlan.consistency`) adds frame updates and, under
`tag_versions = "fix"`, the ID3v2.4 standardization, whose result is spliced as
``[new head] + [original audio] + [tail]`` with the APEv2 tag filtered to its
`MP3GAIN_*` and `REPLAYGAIN_*` items and any ID3v1 tag dropped. Every other write keeps
the standard mutagen save path, which refreshes an existing ID3v1 block and leaves APEv2
bytes alone.
`apply_manifest_track` then performs an opt-in in-place rename, refusing any target that
already exists.
"""

from __future__ import annotations

import dataclasses
import os
import stat
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Final

from mutagen import MutagenError
from mutagen.id3 import ID3, TCON, TDRC, Frames, ID3NoHeaderError

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_files
import ts_inflate
import ts_tag_slice
from ts_changes import format_tag_changes
from ts_errors import AudioChangedError, TagSliceError
from ts_fields import canonical_frame_key, is_protected_key
from ts_consistency import FrameUpdate, TrackConsistencyPlan
from ts_inspect import TrackPlan, is_inspectable_text_frame
from ts_records import (
    CharChange,
    ManifestTrack,
    OutcomeStatus,
    TrackBefore,
    TrackOutcome,
)
from ts_tag_version import (
    KEPT_APE_NAMES,
    TagVersionPlan,
    ape_region,
    filter_ape_tail,
)

#: Streaming buffer size when copying an MP3 to its same-directory temp file.
_COPY_CHUNK_BYTES: Final = 64 * 1024
#: Default creation mode for temporary MP3 copies, narrowed by the process umask.
_TEMP_MODE: Final = 0o666
#: Temporary file suffix and reserved overhead matching `ak_files`.
_TEMP_TAG_DIGITS: Final = 32
_TEMP_SUFFIX: Final = ".tmp"
_TEMP_EXTRA: Final = len(".") + len(".") + _TEMP_TAG_DIGITS + len(_TEMP_SUFFIX)
#: ID3v2 minor version number preserved when saving an existing ID3v2.3 tag.
_ID3V2_3_MINOR: Final = 3
#: Default ID3v2 minor version used for ID3v2.4 (or upgraded ID3v2.2) tags.
_ID3V2_4_MINOR: Final = 4
#: UTF-8, the text encoding of every frame a consistency write creates.
_UTF8: Final = 3
#: Legacy date frames `update_to_v24` would drop or merge; kept when not consolidated.
_LEGACY_DATES: Final = ("TYER", "TDAT", "TIME")


def temp_copy_path(target: Path) -> Path:
    """Return a unique hidden temporary path beside *target* within `NAME_MAX`."""
    head = ak_files.truncate_utf8(target.name, ak_files.NAME_MAX - _TEMP_EXTRA)
    return target.with_name(f".{head}.{uuid.uuid4().hex}{_TEMP_SUFFIX}")


def copy_to_temp(source: Path, temp_path: Path) -> None:
    """Stream regular file *source* into an exclusively created *temp_path*."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    with ak_files.open_regular(source, "rb") as src:
        descriptor = os.open(temp_path, flags, _TEMP_MODE)
        with os.fdopen(descriptor, "wb") as dst:
            while chunk := src.read(_COPY_CHUNK_BYTES):
                dst.write(chunk)
            dst.flush()


def _remove_planned_frames(id3: ID3, removed_keys: frozenset[str]) -> tuple[str, ...]:
    """Delete frames matching *removed_keys* from *id3*, never touching protected keys."""
    removed: list[str] = []
    for frame_id, frame in list(id3.items()):
        key = canonical_frame_key(frame_id, frame)
        if key in removed_keys and not is_protected_key(key):
            del id3[frame_id]
            removed.append(key)
    removed.sort()
    return tuple(removed)


def _apply_char_folds(
    id3: ID3,
    replacements: dict[tuple[str, str], str],
) -> tuple[CharChange, ...]:
    """Fold planned untypable characters on remaining non-lyrics text frames in *id3*."""
    changes: list[CharChange] = []
    for frame_id, frame in sorted(
        id3.items(), key=lambda pair: canonical_frame_key(pair[0], pair[1])
    ):
        key = canonical_frame_key(frame_id, frame)
        if not is_inspectable_text_frame(key, frame):
            continue
        new_text: list[str] = []
        frame_modified = False
        for entry in frame.text:
            replacement = replacements.get((key, entry))
            if replacement is not None:
                new_text.append(replacement)
                changes.append(
                    CharChange(frame_key=key, before=entry, after=replacement)
                )
                frame_modified = True
            else:
                new_text.append(entry)
        if frame_modified:
            frame.text = new_text
    return tuple(changes)


def fsync_file(path: Path) -> None:
    """Flush *path*'s file data to disk before atomic replacement."""
    with ak_files.open_regular(path, "r+b") as handle:
        os.fsync(handle.fileno())


def load_tag(temp_path: Path, name: str, *, allow_missing: bool) -> ID3:
    """Load the temp copy's ID3v2 tag; with *allow_missing*, no tag reads as empty."""
    try:
        return ID3(temp_path, translate=False, load_v1=False)
    except ID3NoHeaderError:
        if allow_missing:
            return ID3()
        raise TagSliceError(f"{name}: no ID3 tag to apply changes to") from None
    except MutagenError as error:
        raise TagSliceError(f"{name}: unreadable ID3 tag: {error}") from error


def _write_updates(id3: ID3, updates: Sequence[FrameUpdate]) -> list[str]:
    """Write each frame update not already on disk; return what was written."""
    changes = []
    for update in updates:
        frames = id3.getall(update.frame_key)
        current = [str(value) for value in frames[0].text] if frames else None
        if current == (None if update.remove else [update.after]):
            continue
        id3.delall(update.frame_key)
        if not update.remove:
            frame_type = Frames[update.frame_key]
            id3.add(frame_type(encoding=_UTF8, text=[update.after]))
        changes.append(update.describe())
    return changes


def _upgrade_frames(id3: ID3) -> None:
    """Convert legacy frames to ID3v2.4, keeping unconsolidated date frames as found.

    `update_to_v24` would drop or guess from a `TYER` the plan could not consolidate;
    D5 never guesses, so those frames are set aside and put back.
    """
    kept = [frame for key in _LEGACY_DATES for frame in id3.getall(key)]
    for key in _LEGACY_DATES:
        id3.delall(key)
    id3.update_to_v24()
    for frame in kept:
        id3.add(frame)


def _standardize(id3: ID3, plan: TagVersionPlan) -> list[str]:
    """Apply a `tag_versions` fix plan to *id3*; return what changed."""
    changes = []
    if plan.consolidate_date is not None:
        id3.delall("TDRC")
        id3.add(TDRC(encoding=_UTF8, text=[plan.consolidate_date]))
        changes.append(f"TDRC: {plan.consolidate_date}")
    for key in plan.remove_legacy_date_frames:
        id3.delall(key)
        changes.append(f"{key}: removed")
    if plan.consolidate_genres is not None:
        id3.delall("TCON")
        id3.add(TCON(encoding=_UTF8, text=list(plan.consolidate_genres)))
        changes.append("TCON: removed duplicate genres")
    if plan.needs_v24_upgrade:
        changes.append(f"ID3v{id3.version[0]}.{id3.version[1]} -> ID3v2.4")
        _upgrade_frames(id3)
    return changes


def _tail_changes(plan: TrackConsistencyPlan | None) -> list[str]:
    """Describe the tail writes a `tag_versions` fix makes."""
    if plan is None or not plan.write_tag_version:
        return []
    version = plan.tag_version
    changes = ["stripped the ID3v1 tail"] if version.strip_id3v1 else []
    if version.filter_ape and version.has_kept_ape:
        changes.append(f"kept only {KEPT_APE_NAMES} APEv2 items")
    elif version.filter_ape:
        changes.append("stripped the APEv2 tail")
    return changes


def _planned_tail(temp_path: Path, plan: TrackConsistencyPlan | None) -> bytes | None:
    """Return the tail a `tag_versions` fix ends with, or None to keep the saved tail.

    Under a fix only the APEv2 tag stays, filtered to its `MP3GAIN_*` and `REPLAYGAIN_*`
    items when the plan says so (an APEv2 tag the filter cannot parse stays as it is).
    Otherwise the tail is the one `mutagen` saves: APEv2 bytes untouched and an
    existing ID3v1 block refreshed from the new ID3v2 text, matching the standard
    tag-cleanup save path.
    """
    if plan is None or not plan.write_tag_version:
        return None
    sliced = ts_tag_slice.slice_mp3(temp_path)
    tail = ts_tag_slice.read_tail_bytes(temp_path, sliced)
    region = ape_region(sliced, tail)
    return filter_ape_tail(region) if plan.tag_version.filter_ape else region


def _edit_tag(
    id3: ID3, plan: TrackPlan, consistency: TrackConsistencyPlan | None
) -> tuple[tuple[str, ...], tuple[CharChange, ...], tuple[str, ...]]:
    """Apply removals, folds, then consistency writes to *id3*, in that order."""
    removed_frames = _remove_planned_frames(id3, frozenset(plan.removed_keys))
    replacements = {
        (check.frame_key, check.before): check.after for check in plan.changed_checks
    }
    char_changes = _apply_char_folds(id3, replacements)
    changes: list[str] = []
    if consistency is not None:
        changes += _write_updates(id3, consistency.updates)
        if consistency.write_tag_version:
            changes += _standardize(id3, consistency.tag_version)
    return removed_frames, char_changes, tuple(changes)


def _save_version(id3: ID3, consistency: TrackConsistencyPlan | None) -> int:
    """Return the ID3v2 minor version to save: 4 when standardizing, else as found."""
    if consistency is not None and consistency.write_tag_version:
        return _ID3V2_4_MINOR
    return _ID3V2_3_MINOR if id3.version[1] == _ID3V2_3_MINOR else _ID3V2_4_MINOR


def _splice_to(source: Path, tail: bytes, target: Path) -> None:
    """Write ``[source head] + [source audio] + [tail]`` to *target*."""
    sliced = ts_tag_slice.slice_mp3(source)
    head = ts_tag_slice.read_head_bytes(source, sliced)
    ts_tag_slice.splice_mp3(source, sliced, head, tail, target)


def verify_audio(candidate: Path, before: TrackBefore, name: str) -> None:
    """Raise `AudioChangedError` unless *candidate*'s audio matches the backup's."""
    after_slice = ts_tag_slice.slice_mp3(candidate)
    if after_slice.audio_sha256 != before.audio_sha256:
        raise AudioChangedError(
            f"audio payload changed for {name}: "
            f"expected {before.audio_sha256}, got {after_slice.audio_sha256}"
        )


def _consistency_writes(plan: TrackPlan) -> TrackConsistencyPlan | None:
    """Return the plan's consistency share when it writes anything, else None."""
    consistency = plan.consistency
    return consistency if consistency is not None and consistency.needs_write else None


def apply_track(
    path: Path,
    plan: TrackPlan,
    before: TrackBefore,
    before_replace: Callable[[Path], None] | None = None,
) -> TrackOutcome:
    """Apply *plan*'s tag and tail writes to *path* atomically (never renames it).

    Returns `TrackOutcome(status=OutcomeStatus.UNCHANGED)` without rewriting *path* when
    *plan* has no changes or none remain to make on disk. Raises `AudioChangedError`
    and deletes every temporary copy without replacing *path* if the written audio
    stream hash differs from `before.audio_sha256`. *before_replace*, when given, is
    called with the fsynced and verified temporary file just before the atomic
    replace, so a caller can record the new bytes' hash while the track still holds
    its old ones; whatever it raises leaves the track untouched.
    """
    if not plan.needs_change:
        return TrackOutcome(status=OutcomeStatus.UNCHANGED)

    ts_inflate.install()
    consistency = _consistency_writes(plan)
    temp_path = temp_copy_path(path)
    spliced: Path | None = None
    try:
        copy_to_temp(path, temp_path)
        tail = _planned_tail(temp_path, consistency)
        id3 = load_tag(temp_path, path.name, allow_missing=consistency is not None)
        removed_frames, char_changes, changes = _edit_tag(id3, plan, consistency)
        tail_changes = _tail_changes(consistency)
        if not (removed_frames or char_changes or changes or tail_changes):
            temp_path.unlink(missing_ok=True)
            return TrackOutcome(status=OutcomeStatus.UNCHANGED)
        if removed_frames or char_changes or changes:
            v2_version = _save_version(id3, consistency)
            id3.save(temp_path, v2_version=v2_version, v23_sep=None)
            fsync_file(temp_path)
        final = temp_path
        if tail is not None:
            spliced = temp_copy_path(path)
            _splice_to(temp_path, tail, spliced)
            final = spliced
        verify_audio(final, before, path.name)
        if before_replace is not None:
            before_replace(final)
        os.replace(final, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        if spliced is not None:
            spliced.unlink(missing_ok=True)
        raise
    temp_path.unlink(missing_ok=True)
    sync_note: tuple[str, ...] = ()
    try:
        ak_files.sync_folder(path.parent)
    except OSError as error:
        sync_note = (f"folder sync failed: {error}",)
    consistency_changes = (*changes, *tail_changes, *sync_note)
    return TrackOutcome(
        status=OutcomeStatus.CHANGED,
        removed_frames=removed_frames,
        char_changes=char_changes,
        consistency_changes=consistency_changes,
        changes=format_tag_changes(removed_frames, char_changes, consistency_changes),
    )


def name_is_taken(target: Path, source: Path) -> bool:
    """Return True when *target* exists and is not the file at *source*.

    A case-only rename on a case-insensitive filesystem names the same file, so it is
    not taken. Symlinks and `lstat` errors are treated conservatively as taken.
    """
    try:
        target_stat = os.lstat(target)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    if stat.S_ISLNK(target_stat.st_mode):
        return True
    try:
        source_stat = os.lstat(source)
    except OSError:
        return True
    return not os.path.samestat(target_stat, source_stat)


def rename_track(path: Path, rename_to: str) -> Path:
    """Move *path* to *rename_to* in its own folder and return the new path.

    The folder is not synced: the caller syncs it once the move is recorded, so a
    failed sync can never hide a move that happened. Raises `ValueError` for a name
    that is not a plain filename, and `FileExistsError` when another file holds the
    target (never overwritten).
    """
    if (
        rename_to in {"", ".", ".."}
        or "\\" in rename_to
        or PurePosixPath(rename_to).name != rename_to
        or PureWindowsPath(rename_to).name != rename_to
    ):
        raise ValueError(f"not a plain filename: {rename_to!r}")
    target = path.with_name(rename_to)
    if name_is_taken(target, path):
        raise FileExistsError(f"{rename_to} already exists")
    os.replace(path, target)
    return target


def _note(outcome: TrackOutcome, note: str, renamed_to: str | None) -> TrackOutcome:
    """Return *outcome* with *note* appended; a rename (*renamed_to*) makes it a change."""
    noted = (*outcome.consistency_changes, note)
    return dataclasses.replace(
        outcome,
        status=outcome.status if renamed_to is None else OutcomeStatus.CHANGED,
        consistency_changes=noted,
        changes=format_tag_changes(
            outcome.removed_frames, outcome.char_changes, noted, renamed_to
        ),
    )


def apply_manifest_track(
    album: Path,
    entry: ManifestTrack,
    plan: TrackPlan,
    before_replace: Callable[[Path], None] | None = None,
) -> ManifestTrack:
    """Apply *plan* to *entry*'s track, then its opt-in rename; return the new entry.

    The tags are written first (`apply_track`, whose errors propagate). A rename then
    moves the track in place and records `renamed_to`; a refused or failed rename
    (an existing target, an OS error, or a target that is not a plain filename)
    leaves the written track where it was and notes why in `consistency_changes`.
    Once the move has happened `renamed_to` is always recorded, so a
    folder sync that fails afterwards is only noted. Raises `ValueError` when
    *entry* has no backup. *before_replace* is passed to `apply_track`.
    """
    if entry.before is None:
        raise ValueError(f"{entry.path} has no backup; refusing to apply")
    path = album / entry.path
    outcome = apply_track(path, plan, entry.before, before_replace)
    rename_to = plan.consistency.rename_to if plan.consistency is not None else None
    if rename_to is None or rename_to == path.name:
        return dataclasses.replace(entry, after=outcome)
    try:
        rename_track(path, rename_to)
    except (OSError, ValueError) as error:
        note = f"rename to {rename_to} refused: {error}"
        return dataclasses.replace(entry, after=_note(outcome, note, None))
    renamed_to = PurePosixPath(entry.path).with_name(rename_to).as_posix()
    note = f"renamed to {renamed_to}"
    try:
        ak_files.sync_folder(path.parent)
    except OSError as error:
        note = f"{note}; folder sync failed: {error}"
    after = _note(outcome, note, renamed_to)
    return dataclasses.replace(entry, after=after, renamed_to=renamed_to)
