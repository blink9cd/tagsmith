"""Lossless byte-for-byte undo for `tagsmith identify` runs.

Acquires the shared `.tagsmith/lock`, refuses when a peer half (`.tagsmith/`,
`.tagsmith-art/`, or `.tagsmith-health/genres/`) holds a newer run not fully undone, verifies `audio_sha256` and
`track-hashes.json` (leaving externally edited tracks untouched), restores saved head
and tail bytes verbatim, and moves renamed tracks back to their original filenames.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import ti_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ak_album
import ak_run_folders
import ts_layout
import ts_manifest
import ts_peer_runs
import ts_undo
import ts_undo_state
from ak_album import AcquireLock
from ti_proposal import IDENTIFY_LAYOUT
from ts_undo import UndoReport


def undo_identify(
    album: Path,
    run_id: str | None,
    acquire_lock: AcquireLock,
    *,
    pending: bool = False,
    announce: Callable[[str], None] | None = None,
) -> UndoReport:
    """Undo the newest identify run (or *run_id*) under the shared album lock.

    With *pending*, selects the newest identify run not fully undone. Refuses if a
    newer pending run exists in `.tagsmith/`, `.tagsmith-art/`, or
    `.tagsmith-health/genres/`.
    """
    resolved = ak_album.resolve_album(album)
    with ak_album.album_lock(resolved, IDENTIFY_LAYOUT, acquire=acquire_lock):
        run_dir = ts_undo_state.select_undo_run(
            resolved, run_id, IDENTIFY_LAYOUT, pending=pending
        )
        ts_peer_runs.refuse_if_peer_newer(
            resolved,
            run_dir.name,
            ts_layout.TAGSMITH_LAYOUT,
            ts_layout.ART_PEER_LAYOUT,
            include_genres=True,
        )
        newest = not ak_run_folders.newer_runs(resolved, run_dir.name, IDENTIFY_LAYOUT)
        manifest = ts_manifest.read_manifest(run_dir)
        if announce is not None:
            announce(run_dir.name)
        return ts_undo.undo_run(resolved, run_dir, manifest, newest=newest)
