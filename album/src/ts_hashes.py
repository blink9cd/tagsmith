"""Each written track's SHA-256 after the write, so undo never overwrites a later edit.

Both halves of tagsmith share this record. `undo` restores a track's raw tag section
from the backup, which would silently erase whatever the owner (or another program,
such as a tag editor) changed since the run. So apply records the hash of each track's
new bytes in the run folder's `track-hashes.json`, rewritten atomically, BEFORE the
atomic replace that puts them in place: the writer calls the recorder once its
temporary copy is confirmed. A kill before the replace leaves the track at its before
hash, a kill after it leaves the track at its recorded after hash, and undo restores
either. Undo compares a track's current hash with both and leaves any track matching
neither alone. A track whose hash was never recorded (an unreadable or foreign record
file) is held the same way.

The tag half starts an empty record before its first write, so a tag run with no record
file at all predates the check (`read_record` returns None) and undoes as it always
did; the art half has always written one, and reads a missing file as empty.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_files
from ts_track_locator import file_digests

#: The run-folder file holding the after-write hashes.
HASHES_FILE: Final = "track-hashes.json"
#: Upper bound on `track-hashes.json` read without following links.
MAX_HASHES_BYTES: Final = 16 * 1024 * 1024
_SCHEMA: Final = 1

#: The sentence undo reports for a track it leaves alone.
HELD_MESSAGE: Final = "changed since the run; left alone"

#: Hashes one file as (file SHA-256, audio SHA-256), or None when it is unreadable.
Digester = Callable[[Path], tuple[str, str] | None]


class HashRecordError(Exception):
    """The after-write hash could not be recorded; the run must stop before the replace.

    Deliberately not an `OSError` or a tool error: those become one track's recorded
    error, while this one ends the run as a record failure.
    """


def read_record(run_dir: Path) -> dict[str, str] | None:
    """The recorded after-write hashes by album-relative path.

    None when the run has no record file (it predates the check); empty when the file
    exists but cannot be read or has an unknown schema, so every written track is held.
    """
    path = run_dir / HASHES_FILE
    try:
        raw = ak_files.read_regular(path, MAX_HASHES_BYTES + 1, follow=False)
    except FileNotFoundError:
        return None
    except OSError:
        return {}
    if len(raw) > MAX_HASHES_BYTES:
        return {}
    try:
        doc = json.loads(raw)
        if not isinstance(doc, dict):
            return {}
        schema = doc.get("schema")
        if type(schema) is not int or schema != _SCHEMA:
            return {}
        after = doc.get("after")
        if not isinstance(after, dict):
            return {}
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in after.items()):
            return {}
        return dict(after)
    except (ValueError, RecursionError):
        return {}


def read_after(run_dir: Path) -> dict[str, str]:
    """The recorded after-write hashes; empty when none or unreadable (the art half)."""
    return read_record(run_dir) or {}


def _write(run_dir: Path, hashes: dict[str, str], label: str) -> None:
    """Rewrite the record atomically; raise `HashRecordError` when it cannot be."""
    doc = {"schema": _SCHEMA, "after": hashes}
    try:
        ak_files.write_confirmed(
            run_dir / HASHES_FILE, json.dumps(doc, indent=2).encode()
        )
    except OSError as error:
        raise HashRecordError(f"could not record {label}: {error}") from error


def start_record(run_dir: Path) -> dict[str, str]:
    """Write an empty record before a run's first write; return the dict to fill.

    Raises `HashRecordError` when it cannot be written.
    """
    _write(run_dir, {}, "the track hashes")
    return {}


def record_after(
    run_dir: Path,
    hashes: dict[str, str],
    rel_path: str,
    new_bytes: Path,
    digester: Digester | None = None,
) -> None:
    """Hash the file *new_bytes* (the track's confirmed new content), add it, rewrite the record.

    *digester* replaces `file_digests` (the art half passes its own name for it, so a
    test can stand in for either). Raises `HashRecordError` when the file cannot be
    hashed or the record not written.
    """
    digests = (digester or file_digests)(new_bytes)
    if digests is None:
        raise HashRecordError(f"cannot hash the new bytes of {rel_path}")
    _write(run_dir, {**hashes, rel_path: digests[0]}, f"{rel_path}'s hash")
    hashes[rel_path] = digests[0]


def changed_since(
    track: Path,
    before: str,
    after: str | None,
    *,
    audio: str | None = None,
    digester: Digester | None = None,
) -> str | None:
    """HELD_MESSAGE when *track* matches neither hash; None when undo may restore it.

    A track that cannot be read is not judged here: undo reports it as missing. With
    *audio* (the backed-up audio SHA-256), a track whose audio differs is not judged
    either, so undo's own "audio payload changed" refusal names the real cause.
    *digester* replaces `file_digests`, as in `record_after`.
    """
    digests = (digester or file_digests)(track)
    if digests is None or digests[0] in (before, after):
        return None
    if audio is not None and digests[1] != audio:
        return None
    return HELD_MESSAGE
