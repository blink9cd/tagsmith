"""Run-folder fixtures for the undo-state tests: readable manifests and sidecar records.

A run is written with `ts_manifest.write_manifest`, as the tools write it, holding by
default one track with a backup that is not undone, so a run in any state but `undone`
still has something left to revert. Pass ``tracks=()`` (or tracks of your own) to say
otherwise. Callers put the album's ``src`` folder on `sys.path` first.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import ts_layout
import ts_manifest
from ts_records import Manifest, ManifestTrack, RunState, TrackBefore

#: A track whose backup is recorded and not undone: the run can still revert it.
PENDING_TRACK: Final = ManifestTrack(
    "01.mp3", TrackBefore("0" * 64, "0" * 64, 0, 0), undone=False
)
#: The same track once undone.
UNDONE_TRACK: Final = ManifestTrack(
    "01.mp3", TrackBefore("0" * 64, "0" * 64, 0, 0), undone=True
)
#: A track the run left unchanged, so it holds no backup.
CLEAN_TRACK: Final = ManifestTrack("02.mp3", None)
#: The art half's sidecar record name (`ta_layout.SIDECAR_RECORD`, not imported here).
SIDECAR_RECORD: Final = "sidecar.json"


def write_run(
    album: Path,
    folder: str,
    run_id: str,
    state: RunState,
    tracks: Sequence[ManifestTrack] = (PENDING_TRACK,),
) -> Path:
    """Write run *run_id* under *album*/*folder* in *state* holding *tracks*."""
    run = album / folder / run_id
    run.mkdir(parents=True, exist_ok=True)
    ts_manifest.write_manifest(run, Manifest(run_id, state, "0" * 64, tuple(tracks)))
    return run


def tag_run(
    album: Path,
    run_id: str,
    state: RunState,
    tracks: Sequence[ManifestTrack] = (PENDING_TRACK,),
) -> Path:
    """Write a tag-half run (under ``.tagsmith``)."""
    return write_run(album, ts_layout.RUN_FOLDER_NAME, run_id, state, tracks)


def art_run(
    album: Path,
    run_id: str,
    state: RunState,
    tracks: Sequence[ManifestTrack] = (PENDING_TRACK,),
) -> Path:
    """Write an art-half run (under ``.tagsmith-art``)."""
    return write_run(album, ts_layout.ART_RUN_FOLDER_NAME, run_id, state, tracks)


def write_sidecar(run: Path, entries: Sequence[dict[str, object]]) -> None:
    """Write *run*'s sidecar record in the art half's format, schema 1."""
    write_sidecar_bytes(run, json.dumps({"schema": 1, "entries": list(entries)}))


def write_sidecar_bytes(run: Path, text: str) -> None:
    """Write *text* as *run*'s sidecar record, for records that are malformed."""
    (run / SIDECAR_RECORD).write_text(text, encoding="utf-8", newline="\n")
