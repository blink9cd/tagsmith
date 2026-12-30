"""The fix records in ``.tagsmith/fix/``, as the tag half's accept and prune judge them.

`tagsmith fix` writes one run-id folder there per fix: a record naming the runs its two
halves made, and the cover's pictures before and after. It is no backup, so accept
discards the folder with the runs, and prune removes a record once every run it names is
gone. Both do so under the album lock.

A fix takes that lock only step by step, so holding it does not mean that no fix is
running. A running fix holds its own record's lock (`FIX_LOCK_NAME`) from the moment the
record exists, taken while it still holds the album lock, until it ends. A caller here
holds the album lock, so no fix can start between the look and the removal. The system
frees a dead process's lock, so a fix that was killed never blocks either mode.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_files
import ak_prune
import ak_run_folders
from ak_album import AcquireLock
from ak_errors import AlbumKitError
from ak_layout import ToolLayout
from ak_prune import PRUNING_SUFFIX, Delete, Verdict
from ts_layout import (
    ART_PEER_LAYOUT,
    FIX_FOLDER_NAME,
    FIX_LOCK_NAME,
    FIX_RECORD_NAME,
    RUN_FOLDER_NAME,
    TAGSMITH_LAYOUT,
)

#: The one record schema this reader knows; a record of another is kept, not guessed at.
RECORD_SCHEMA: Final = 1
#: The largest record read, far past one for an album of thousands of tracks.
MAX_RECORD_BYTES: Final = 16 * 1024 * 1024
#: The record's keys naming a run, each with the half that made it.
_RUN_KEYS: Final = (("tags_run", TAGSMITH_LAYOUT), ("art_run", ART_PEER_LAYOUT))


class FixRecordError(AlbumKitError):
    """A fix record that does not say which runs its fix made."""


class FixOutcome(StrEnum):
    """What prune does with one fix record, as its report row says it."""

    REMOVE = "removed: the runs it names are gone"
    REMOVE_LEFTOVER = "removed: left by an earlier prune"
    KEEP_RUNNING = "kept: its fix is still running"
    KEEP_RUN = "kept: a run it names is still here"
    KEEP_NO_RUN = "kept: it names no run"
    KEEP_UNREADABLE = "kept: cannot tell which runs it names"


@dataclass(frozen=True)
class FixRow:
    """One fix record's outcome, why when it was kept unread, and its removal's error."""

    name: str
    outcome: FixOutcome
    detail: str | None = None
    error: str | None = None

    @property
    def removes(self) -> bool:
        """Whether the outcome removes the record."""
        return self.outcome in (FixOutcome.REMOVE, FixOutcome.REMOVE_LEFTOVER)


def fix_parent(album: Path) -> Path:
    """The folder holding *album*'s fix records."""
    return album / RUN_FOLDER_NAME / FIX_FOLDER_NAME


def holds_fix_records(entry: Path, layout: ToolLayout) -> bool:
    """Whether *entry* of *layout*'s run folder is the tag half's real fix folder."""
    return (
        layout.run_folder_name == RUN_FOLDER_NAME
        and entry.name == FIX_FOLDER_NAME
        and _is_real_folder(entry)
    )


def _is_real_folder(entry: Path) -> bool:
    """Whether *entry* is a folder, and no link or junction."""
    return not ak_run_folders.is_link_or_junction(entry) and entry.is_dir()


def is_running(record_dir: Path, acquire_lock: AcquireLock) -> bool:
    """Whether the fix that owns *record_dir* still holds its lock.

    A record with no lock file, from before fixes held one, is finished, as is one with
    anything but a regular file under the name, which no fix puts there. Raises the
    `OSError` of a lock that cannot be tried.
    """
    path = record_dir / FIX_LOCK_NAME
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
    except FileNotFoundError:
        return False
    lock = acquire_lock(path)
    if lock is None:
        return True
    lock.release()
    return False


# --- Accept --------------------------------------------------------------------------


def accept_refusals(folder: Path, acquire_lock: AcquireLock) -> tuple[str, ...]:
    """Why accept may not discard *folder*, the fix folder: one reason per bad entry.

    Each entry must be a real folder under a run id, and its fix must not be running.
    What a record holds is not judged, so a damaged one never blocks accept.
    """
    where = f"{folder.parent.name}/{folder.name}"
    reasons: list[str] = []
    for entry in sorted(folder.iterdir(), key=lambda item: item.name):
        name = f"{folder.name}/{entry.name}"
        if not _is_real_folder(entry):
            reasons.append(f"{name}: unknown entry inside {where}")
        elif ak_run_folders.run_order(entry.name) is None:
            reasons.append(f"{name}: unknown directory inside {where}")
        else:
            reasons.extend(_running_refusal(entry, name, acquire_lock))
    return tuple(reasons)


def _running_refusal(
    record_dir: Path, name: str, acquire_lock: AcquireLock
) -> Iterator[str]:
    """The refusal for *record_dir* when its fix is running, or may be."""
    try:
        if is_running(record_dir, acquire_lock):
            yield f"{name}: a fix of this album is still running"
    except OSError as error:
        yield f"{name}: cannot tell whether its fix is running ({error})"


# --- Prune ---------------------------------------------------------------------------


# fuzz-target
def named_runs(data: bytes) -> tuple[tuple[str, ToolLayout], ...]:
    """The runs a record's bytes name, each with its half's layout.

    Raises `FixRecordError` for anything but a record of `RECORD_SCHEMA` whose run keys
    each hold a run id or null.
    """
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError) as error:
        raise FixRecordError(f"{FIX_RECORD_NAME} is not JSON") from error
    schema = doc.get("schema") if isinstance(doc, dict) else None
    if not isinstance(doc, dict) or type(schema) is not int or schema != RECORD_SCHEMA:
        raise FixRecordError(f"{FIX_RECORD_NAME} is not schema {RECORD_SCHEMA}")
    runs: list[tuple[str, ToolLayout]] = []
    for key, layout in _RUN_KEYS:
        run_id = doc.get(key, "")
        if run_id is None:
            continue
        if not isinstance(run_id, str) or ak_run_folders.run_order(run_id) is None:
            raise FixRecordError(f"{FIX_RECORD_NAME} has no run id under {key}")
        runs.append((run_id, layout))
    return tuple(runs)


def _read_named_runs(record_dir: Path) -> tuple[tuple[str, ToolLayout], ...]:
    """`named_runs` of the record in *record_dir*, read without following a link."""
    path = record_dir / FIX_RECORD_NAME
    data = ak_files.read_regular(path, MAX_RECORD_BYTES + 1, follow=False)
    if len(data) > MAX_RECORD_BYTES:
        raise FixRecordError(f"{FIX_RECORD_NAME} exceeds the size limit")
    return named_runs(data)


def _entry_names(album: Path, layout: ToolLayout) -> frozenset[str]:
    """Every name in *layout*'s run folder; a linked folder is refused, not empty."""
    ak_run_folders.refuse_linked_run_folder(album, layout)
    parent = ak_run_folders.run_parent(album, layout)
    return frozenset() if parent is None else frozenset(os.listdir(parent))


def _judge(
    album: Path, record_dir: Path, going: frozenset[str], acquire_lock: AcquireLock
) -> FixRow:
    """*record_dir*'s row, with the tag runs *going* counted as gone."""
    name = record_dir.name
    if name.endswith(PRUNING_SUFFIX):
        return FixRow(name, FixOutcome.REMOVE_LEFTOVER)
    try:
        if is_running(record_dir, acquire_lock):
            return FixRow(name, FixOutcome.KEEP_RUNNING)
        runs = _read_named_runs(record_dir)
        if not runs:
            return FixRow(name, FixOutcome.KEEP_NO_RUN)
        left = {
            RUN_FOLDER_NAME: _entry_names(album, TAGSMITH_LAYOUT) - going,
            ART_PEER_LAYOUT.run_folder_name: _entry_names(album, ART_PEER_LAYOUT),
        }
    except (AlbumKitError, OSError) as error:
        return FixRow(name, FixOutcome.KEEP_UNREADABLE, detail=str(error))
    here = any(run_id in left[layout.run_folder_name] for run_id, layout in runs)
    return FixRow(name, FixOutcome.KEEP_RUN if here else FixOutcome.REMOVE)


def record_dirs(album: Path) -> tuple[Path, ...]:
    """*album*'s fix records by name, after what a stopped prune left of any.

    Leftovers come first, so none blocks the rename of the record it is named for. An
    entry that is no record is left out, as a run prune passes over a name that is no
    run id. Raises the `OSError` of a fix folder that cannot be listed.
    """
    folder = fix_parent(album)
    if not _is_real_folder(folder):
        return ()
    found = (
        entry
        for entry in folder.iterdir()
        if ak_run_folders.run_order(entry.name.removesuffix(PRUNING_SUFFIX)) is not None
        and _is_real_folder(entry)
    )
    return tuple(
        sorted(found, key=lambda e: (not e.name.endswith(PRUNING_SUFFIX), e.name))
    )


def _remove(row: FixRow, folder: Path, delete: Delete) -> FixRow:
    """*row* with its record removed from *folder*, or with the error that stopped it."""
    kind = (
        ak_prune.Outcome.REMOVE_LEFTOVER
        if row.outcome is FixOutcome.REMOVE_LEFTOVER
        else ak_prune.Outcome.REMOVE_UNDONE
    )
    error = ak_prune.remove_folder(Verdict(row.name, None, kind, parent=folder), delete)
    return FixRow(row.name, row.outcome, row.detail, error)


def prune_records(
    album: Path,
    records: tuple[Path, ...],
    *,
    going: frozenset[str],
    dry_run: bool,
    acquire_lock: AcquireLock,
    delete: Delete,
) -> tuple[FixRow, ...]:
    """Remove those of *records* whose runs are all gone; one row for each record.

    The caller holds the album lock, listed *records* (`record_dirs`), and has pruned
    the tag runs already. *going* names the runs a dry run would have removed, and is
    empty for a real one, which goes by what is still there.
    """
    rows = tuple(_judge(album, entry, going, acquire_lock) for entry in records)
    if dry_run:
        return rows
    folder = fix_parent(album)
    return tuple(_remove(row, folder, delete) if row.removes else row for row in rows)
