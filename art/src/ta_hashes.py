"""The art half's view of the shared after-write hash record (`ts_hashes`).

The record, its file name, schema, and the before/after comparison live once, in the
album half's `ts_hashes`, so the two halves cannot drift. Art reads a missing record
as empty (`read_after`), since every art run that wrote a track has one.
"""

from __future__ import annotations

from pathlib import Path

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_files as ak_files
import ts_hashes
from ts_hashes import HASHES_FILE as HASHES_FILE
from ts_hashes import HELD_MESSAGE as HELD_MESSAGE
from ts_hashes import HashRecordError as HashRecordError
from ts_hashes import read_after as read_after
from ts_track_locator import file_digests


def record_after(
    run_dir: Path, hashes: dict[str, str], rel_path: str, new_bytes: Path
) -> None:
    """Hash the file *new_bytes* (the track's confirmed new content), add it, rewrite the record.

    Raises `HashRecordError` when the file cannot be hashed or the record not written.
    """
    ts_hashes.record_after(run_dir, hashes, rel_path, new_bytes, file_digests)


def changed_since(track: Path, before: str, after: str | None) -> str | None:
    """`ts_hashes.changed_since` through this module's `file_digests` (art's seam)."""
    return ts_hashes.changed_since(track, before, after, digester=file_digests)
