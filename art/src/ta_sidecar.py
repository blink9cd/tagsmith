"""The sidecar image beside the tracks: backed up, written atomically, and undone.

Before anything changes, every sidecar the write touches (the target name, a case
variant of it, and any other sidecar it replaces) is copied into ``<run>/sidecar/`` and
recorded in `sidecar.json`. Names compare with `str.casefold`, because macOS and
Windows folders ignore letter case: ``Folder.jpg`` and ``folder.jpg`` can be one file.
Every recorded sidecar other than the exact target name is removed BEFORE the target is
written, so no unlink can ever follow the write and delete the new file through a
case-insensitive alias. Undo restores each original byte for byte under its recorded
name, or removes the one the run created, and leaves alone (reporting it) a sidecar
changed by hand since the run. A name the run planned but never wrote can open an
original through the same alias, so undo checks the spelling on disk before it takes
that file for the run's own (`is_original_by_another_case`).
"""

from __future__ import annotations

import dataclasses
import json
import os
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_files
from ta_layout import SIDECAR_RECORD
from ta_types import IMAGE_LIMIT_BYTES, ArtError, Sidecar, sha256_hex

#: The run-folder subfolder holding sidecar backups.
SIDECAR_DIR: Final = "sidecar"
_SCHEMA: Final = 1


@dataclass(frozen=True)
class SidecarWrite:
    """The sidecar to write: its name (lower case unless the album's own) and bytes."""

    name: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class SidecarEntry:
    """One sidecar a run touched: whether it existed, its hashes, its backup."""

    name: str
    existed: bool
    sha256_before: str | None
    backup: str | None
    sha256_after: str | None = None
    undone: bool = False


@dataclass(frozen=True)
class SidecarUndo:
    """What undoing a run's sidecars did, and what it left alone.

    *changed* is True when the album's bytes changed: a sidecar already as it was before
    the run is noted as restored all the same. A file the run planned to create
    gets a note only when the undo removed it.
    """

    notes: tuple[str, ...]
    errors: tuple[str, ...]
    changed: bool = False


def follow_cover(
    sidecars: Sequence[Sidecar], before: bytes, after: bytes
) -> SidecarWrite | None:
    """The rewrite keeping a sidecar in step with an embedded cover apply reworks.

    When the album's one sidecar held the embedded cover's bytes (*before*) and apply
    changes them to *after*, the sidecar gets *after* under its own name, so apply never
    leaves the "sidecar differs" finding it reports. It goes through the
    usual backup, record, and undo. None when nothing changes, or when the sidecar
    differed already or there are several: those stay the user's call.
    """
    if after == before or len(sidecars) != 1 or sidecars[0].data != before:
        return None
    return SidecarWrite(sidecars[0].name, after)


def _read(path: Path) -> bytes | None:
    """Return *path*'s bytes, never read through a link; None when absent."""
    try:
        return ak_files.read_regular(path, IMAGE_LIMIT_BYTES + 1, follow=False)
    except FileNotFoundError:
        return None


def write_record(run_dir: Path, entries: Sequence[SidecarEntry]) -> None:
    """Write `sidecar.json` atomically."""
    doc = {"schema": _SCHEMA, "entries": [dataclasses.asdict(e) for e in entries]}
    ak_files.write_confirmed(
        run_dir / SIDECAR_RECORD, json.dumps(doc, indent=2).encode()
    )


def _valid_sidecar_name(name: object) -> str:
    """Return *name* if it is a single plain filename, else raise `ArtError`."""
    if (
        not isinstance(name, str)
        or not name
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or PurePosixPath(name).name != name
        or PureWindowsPath(name).name != name
    ):
        raise ArtError(f"{SIDECAR_RECORD} has invalid sidecar name: {name!r}")
    return name


def _parse_entry(raw: object) -> SidecarEntry:
    """Validate one raw JSON entry from `sidecar.json` into a `SidecarEntry`."""
    if not isinstance(raw, dict):
        raise ArtError(f"{SIDECAR_RECORD} entry must be an object")
    name = _valid_sidecar_name(raw.get("name"))
    existed = raw.get("existed")
    if not isinstance(existed, bool):
        raise ArtError(f"{SIDECAR_RECORD} entry 'existed' must be a bool")
    sha256_before = raw.get("sha256_before")
    if sha256_before is not None and not isinstance(sha256_before, str):
        raise ArtError(f"{SIDECAR_RECORD} entry 'sha256_before' must be a string")
    backup = raw.get("backup")
    if backup is not None and not isinstance(backup, str):
        raise ArtError(f"{SIDECAR_RECORD} entry 'backup' must be a string")
    sha256_after = raw.get("sha256_after")
    if sha256_after is not None and not isinstance(sha256_after, str):
        raise ArtError(f"{SIDECAR_RECORD} entry 'sha256_after' must be a string")
    undone = raw.get("undone", False)
    if not isinstance(undone, bool):
        raise ArtError(f"{SIDECAR_RECORD} entry 'undone' must be a bool")
    return SidecarEntry(
        name=name,
        existed=existed,
        sha256_before=sha256_before,
        backup=backup,
        sha256_after=sha256_after,
        undone=undone,
    )


def read_record(run_dir: Path) -> tuple[SidecarEntry, ...]:
    """Read `sidecar.json`; ``()`` when the run touched no sidecar."""
    data = _read(run_dir / SIDECAR_RECORD)
    if data is None:
        return ()
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError) as error:
        raise ArtError(f"{SIDECAR_RECORD} is unreadable: {error}") from error
    if not isinstance(doc, dict):
        raise ArtError(f"{SIDECAR_RECORD} must be a JSON object")
    schema = doc.get("schema")
    if type(schema) is not int or schema != _SCHEMA:
        raise ArtError(f"{SIDECAR_RECORD} has unsupported schema: {schema!r}")
    entries = doc.get("entries")
    if not isinstance(entries, list):
        raise ArtError(f"{SIDECAR_RECORD} 'entries' must be a list")
    return tuple(_parse_entry(raw) for raw in entries)


def _names_to_back_up(
    album: Path, write: SidecarWrite, present: Sequence[str]
) -> list[str]:
    """The target's on-disk spellings (or the target itself), then the other sidecars.

    Names that casefold alike are one file on a case-insensitive folder, so each such
    group keeps one name: the spelling actually on disk, else the first given.
    """
    on_disk = set(os.listdir(album))
    wanted = write.name.casefold()
    spellings = sorted(n for n in on_disk if n.casefold() == wanted)
    names = spellings or [write.name]
    groups: dict[str, str] = {}
    for name in present:
        key = name.casefold()
        if key != wanted and (key not in groups or name in on_disk):
            groups[key] = name
    return [*names, *groups.values()]


def back_up_sidecars(
    album: Path, run_dir: Path, write: SidecarWrite, present: Sequence[str]
) -> tuple[SidecarEntry, ...]:
    """Back up the target, its case variants, and every other sidecar; record them.

    The record already names the bytes the write will leave (`sha256_after`), and the
    lower-case target when only a case variant exists, so a death after the write but
    before the final record still undoes to the originals.
    """
    after = sha256_hex(write.data)
    entries: list[SidecarEntry] = []
    for name in _names_to_back_up(album, write, present):
        data = _read(album / name)
        sha_after = after if name == write.name else None
        if data is None:
            entries.append(SidecarEntry(name, False, None, None, sha_after))
            continue
        backup = f"{SIDECAR_DIR}/{name}"
        ak_files.write_confirmed(ak_files.inside_run_folder(run_dir, backup), data)
        entries.append(SidecarEntry(name, True, sha256_hex(data), backup, sha_after))
    if all(e.name != write.name for e in entries):
        # Only a case variant exists: the new lower-case file is the run's own.
        entries.append(SidecarEntry(write.name, False, None, None, after))
    write_record(run_dir, entries)
    return tuple(entries)


def write_sidecars(
    album: Path, run_dir: Path, entries: Sequence[SidecarEntry], write: SidecarWrite
) -> tuple[SidecarEntry, ...]:
    """Remove the other recorded sidecars, then write the target, and record the result.

    The removals come first: a case variant of the target may be the very file the
    write replaces, so unlinking it afterwards would delete the new sidecar.
    `ak_files.write_confirmed` writes through a temporary file and one `os.replace`,
    so the target is never seen half written, and reads it back.
    """
    for entry in entries:
        if entry.existed and entry.name != write.name:
            os.unlink(album / entry.name)
    ak_files.write_confirmed(album / write.name, write.data)
    ak_files.sync_folder(album)
    write_record(run_dir, entries)
    return tuple(entries)


def is_original_by_another_case(
    entry: SidecarEntry,
    sha: str,
    entries: Sequence[SidecarEntry],
    on_disk: Collection[str],
) -> bool:
    """Whether the file *entry*'s name opened is an original the run never replaced.

    *entry* names a file the run meant to create, *sha* hashes what that name opened,
    and *on_disk* lists the folder's real spellings. Both the spelling and the bytes
    must say so: the original may hold the very bytes the run meant to write, and the
    run's own file may since have been renamed. Any spelling but the run's counts, as
    the original may have been renamed too.
    """
    if entry.existed or entry.name in on_disk:
        return False
    return any(
        other.existed
        and other.name.casefold() == entry.name.casefold()
        and other.sha256_before == sha
        for other in entries
    )


def _undo_one(
    album: Path, run_dir: Path, entry: SidecarEntry, entries: Sequence[SidecarEntry]
) -> tuple[str | None, bool]:
    """Undo one of *entries*: an error sentence (None when done), and if bytes changed."""
    try:
        path = ak_files.inside_run_folder(album, entry.name)
        current = _read(path)
        current_sha = None if current is None else sha256_hex(current)
        if current_sha is not None and is_original_by_another_case(
            entry, current_sha, entries, os.listdir(album)
        ):
            return (
                None,
                False,
            )  # the run's file is not there; the original stays untouched
        # Neither the run's write nor the original: changed by hand; the user's file wins.
        if current_sha not in (entry.sha256_after, entry.sha256_before):
            return f"{entry.name}: changed since the run; left alone", False
        if not entry.existed:
            if current is not None:
                os.unlink(path)
                ak_files.sync_folder(album)
            return None, current is not None
        if current_sha == entry.sha256_before:
            return None, False
        if entry.backup is None:
            return f"{entry.name}: its backup is missing or changed; left alone", False
        saved = _read(ak_files.inside_run_folder(run_dir, entry.backup))
        if saved is None or sha256_hex(saved) != entry.sha256_before:
            return f"{entry.name}: its backup is missing or changed; left alone", False
        ak_files.write_confirmed(path, saved)
        ak_files.sync_folder(album)
        return None, True
    except (OSError, ak_files.OutsideRunFolderError) as error:
        return f"{entry.name}: {error}", False


def undo_sidecars(album: Path, run_dir: Path) -> SidecarUndo:
    """Restore or remove every sidecar the run touched, then mark the record undone.

    Entries the run wrote go first, so the new file is gone before an original that a
    case-insensitive folder knows by the same name is put back.
    """
    entries = read_record(run_dir)
    pending = sorted(
        (e for e in entries if not e.undone), key=lambda e: e.sha256_after is None
    )
    errors: list[str] = []
    finished: set[str] = set()
    notes: list[str] = []
    changed = False
    for entry in pending:
        error, rewrote = _undo_one(album, run_dir, entry, entries)
        changed = changed or rewrote
        if error is not None:
            errors.append(error)
            continue
        finished.add(entry.name)
        if entry.existed:
            notes.append(f"{entry.name}: restored")
        elif rewrote:
            notes.append(f"{entry.name}: removed")
    if finished:
        # An errored entry stays pending, so a retry after the user's edit is undone.
        write_record(
            run_dir,
            [
                dataclasses.replace(e, undone=e.undone or e.name in finished)
                for e in entries
            ],
        )
    return SidecarUndo(notes=tuple(notes), errors=tuple(errors), changed=changed)
