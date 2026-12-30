"""Raw MP3 tag-section snapshot backup and run-folder creation for tagsmith.

Creates ``<album>/.tagsmith/<run-id>/`` exclusively via `ak_run_folders`, writes exact
raw `.id3v2` head and `.tail` bytes for dirty tracks via `ak_files.write_confirmed`,
records clean tracks with ``before=None`` and ``status="unchanged"``, and writes
``manifest.json`` with ``state="backed_up"``. The caller holds the album lock.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_files
import ak_run_folders
import ts_manifest
import ts_tag_slice
from ak_layout import ToolLayout
from ts_inspect import TrackPlan
from ts_layout import TAGSMITH_LAYOUT
from ts_records import (
    Manifest,
    ManifestTrack,
    OutcomeStatus,
    RunState,
    TrackBefore,
    TrackOutcome,
)
from ts_rules import Rules

#: Subdirectory inside a run folder holding raw `.id3v2` and `.tail` tag snapshots.
_TAGS_DIR: Final = "tags"
#: Suffix for raw ID3v2 head byte backups.
_HEAD_SUFFIX: Final = ".id3v2"
#: Suffix for raw APEv2/ID3v1 tail byte backups.
_TAIL_SUFFIX: Final = ".tail"
#: Bytes reserved after a backup stem for `.id3v2` / `.tail` suffixes.
_ENDING_RESERVE: Final = 16


def run_id_base(started: datetime) -> str:
    """Return the UTC run-ID timestamp prefix for *started*."""
    return started.astimezone(UTC).strftime(ak_run_folders.RUN_ID_FORMAT)


def create_run_dir(
    album: Path, started: datetime, layout: ToolLayout = TAGSMITH_LAYOUT
) -> Path:
    """Create and return an exclusive run directory under ``<album>/<run folder>/``.

    The run folder is *layout*'s (``.tagsmith`` by default). Refuses a symlinked run
    folder or lock via `refuse_linked_run_folder`.
    """
    ak_run_folders.refuse_linked_run_folder(album, layout)
    parent = album / layout.run_folder_name
    parent.mkdir(exist_ok=True)
    return ak_run_folders.make_exclusive_dir(parent, run_id_base(started))


def _export_stem(rel_path: str) -> str:
    """Build a filesystem-safe relative backup stem for album-relative *rel_path*."""
    stem = PurePosixPath(rel_path).with_suffix("")
    short = ak_files.fit_name(stem.name, "", _ENDING_RESERVE)
    return stem.with_name(short).as_posix()


def _claim_stem(rel_path: str, taken: set[str]) -> str:
    """Claim a unique backup stem for *rel_path* or raise `FileExistsError` on collision."""
    stem = _export_stem(rel_path)
    key = unicodedata.normalize("NFC", stem).casefold()
    if key in taken:
        raise FileExistsError(
            f"{rel_path} backs up as {stem!r}, colliding with an earlier track"
        )
    taken.add(key)
    return stem


def _back_up_dirty_track(
    run_dir: Path,
    mp3: Path,
    rel_path: str,
    taken: set[str],
) -> ManifestTrack:
    """Snapshot raw head/tail tag bytes of one dirty track into *run_dir*."""
    try:
        stem = _claim_stem(rel_path, taken)
        sliced = ts_tag_slice.slice_mp3(mp3)
        head_len = sliced.head_end
        tail_len = sliced.file_size - sliced.tail_start

        head_backup: str | None = None
        if head_len > 0:
            head_backup = f"{_TAGS_DIR}/{stem}{_HEAD_SUFFIX}"
            head_bytes = ts_tag_slice.read_head_bytes(mp3, sliced)
            ak_files.write_confirmed(run_dir / head_backup, head_bytes)

        tail_backup: str | None = None
        if tail_len > 0:
            tail_backup = f"{_TAGS_DIR}/{stem}{_TAIL_SUFFIX}"
            tail_bytes = ts_tag_slice.read_tail_bytes(mp3, sliced)
            ak_files.write_confirmed(run_dir / tail_backup, tail_bytes)

        before = TrackBefore(
            file_sha256_before=sliced.file_sha256,
            audio_sha256=sliced.audio_sha256,
            head_len=head_len,
            tail_len=tail_len,
            head_backup=head_backup,
            tail_backup=tail_backup,
        )
        return ManifestTrack(path=rel_path, before=before)
    except Exception as error:
        outcome = TrackOutcome(
            status=OutcomeStatus.ERROR,
            error=f"backup: {type(error).__name__}: {error}",
        )
        return ManifestTrack(path=rel_path, before=None, after=outcome)


def back_up_tracks(
    album: Path,
    tracks: Sequence[Path],
    dirty: frozenset[Path],
    rules_digest: str,
    now: datetime,
    *,
    layout: ToolLayout,
) -> tuple[Path, Manifest]:
    """Create a run folder under *layout*, back up *dirty* tracks, and write `manifest.json`.

    Tracks not in *dirty* are recorded with ``before=None`` and
    ``status=OutcomeStatus.UNCHANGED`` with no backup files written. Returns
    ``(run_dir, manifest)`` with ``state=RunState.BACKED_UP``. Shared by the tag half
    and the art half, which pass their own layout and digest.
    """
    run_dir = create_run_dir(album, now, layout)
    taken: set[str] = set()
    entries: list[ManifestTrack] = []
    for mp3 in tracks:
        rel_path = mp3.relative_to(album).as_posix()
        if mp3 not in dirty:
            entries.append(
                ManifestTrack(
                    path=rel_path,
                    before=None,
                    after=TrackOutcome(status=OutcomeStatus.UNCHANGED),
                )
            )
        else:
            entries.append(_back_up_dirty_track(run_dir, mp3, rel_path, taken))

    manifest = Manifest(
        run_id=run_dir.name,
        state=RunState.BACKED_UP,
        rules_digest=rules_digest,
        tracks=tuple(entries),
    )
    ts_manifest.write_manifest(run_dir, manifest)
    return run_dir, manifest


def back_up_album(
    album: Path,
    tracks: Sequence[Path],
    plans: Mapping[Path, TrackPlan],
    rules: Rules,
    now: datetime,
) -> tuple[Path, Manifest]:
    """Create a run folder, back up dirty tracks' raw tag bytes, and write `manifest.json`.

    Clean tracks (`not plans[mp3].needs_change`) are recorded with ``before=None`` and
    ``status=OutcomeStatus.UNCHANGED`` with no backup files written. Returns
    ``(run_dir, manifest)`` with ``state=RunState.BACKED_UP``.
    """
    dirty = frozenset(mp3 for mp3 in tracks if plans[mp3].needs_change)
    return back_up_tracks(
        album, tracks, dirty, rules.digest, now, layout=TAGSMITH_LAYOUT
    )
