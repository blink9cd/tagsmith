"""Undo an art run: its tracks through `ts_undo`, then its sidecars (`ta_sidecar`).

Undo refuses when the tag half holds a newer run on the album: restoring this run's
raw tag section would silently revert that run's tag changes (spec section 3). The cover
it takes away is saved in the run folder first (`ta_media`), for a reader to show.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_album
import ak_run_folders
import ta_hashes
import ta_media
import ta_sidecar
import ts_layout
import ts_manifest
import ts_peer_runs
import ts_undo
import ts_undo_state
from ak_album import AcquireLock
from ta_layout import ART_LAYOUT
from ta_sidecar import SidecarUndo
from ts_records import Manifest, ManifestTrack
from ts_track_locator import TrackLocator
from ts_undo import UndoReport, UndoStatus, UndoTrackResult


@dataclass(frozen=True)
class ArtUndoReport:
    """The tracks' undo and the sidecars' undo.

    *media_error* says why the undo's before and after pictures were not saved. It is
    no error of the undo, which restored the album all the same.
    """

    tracks: UndoReport
    sidecars: SidecarUndo
    media_error: str | None = None

    @property
    def has_errors(self) -> bool:
        """True when either half reports an error, or the track undo was cut short."""
        cut_short = self.tracks.record_error is not None or self.tracks.interrupted
        return (
            bool(self.sidecars.errors)
            or self.tracks.has_errors
            or cut_short
            or bool(self.tracks.not_reached)
        )

    def changed_paths(self, album: Path) -> tuple[str, ...]:
        """Absolute paths of the tracks this undo restored; never a sidecar."""
        return self.tracks.changed_paths(album)


def _held_result(entry: ManifestTrack, message: str) -> UndoTrackResult:
    """An error result for a track undo leaves alone: it changed since the run."""
    return UndoTrackResult(entry.path, UndoStatus.ERROR, f"{entry.path}: {message}")


def _undo_tracks(
    album: Path, run_dir: Path, manifest: Manifest, *, newest: bool
) -> UndoReport:
    """Undo the run's tracks one at a time, leaving any changed since the run alone.

    A track whose current hash matches neither the recorded before nor after hash was
    edited by someone else; restoring its old tag section would erase that edit, so it
    is reported as an error and stays pending (a later undo restores it once the edit
    is reverted). Art checks first, so a held track never reaches `ts_undo`, which
    applies the same `ts_hashes` check again to each track it is asked to restore.
    """
    after = ta_hashes.read_after(run_dir)
    locator = TrackLocator(album, manifest.tracks)
    results: list[UndoTrackResult] = []
    current = manifest
    paths = [e.path for e in manifest.tracks]
    for position, path in enumerate(paths):
        entry = next(e for e in current.tracks if e.path == path)
        if entry.before is None or entry.undone:
            status = (
                UndoStatus.UNCHANGED
                if entry.before is None
                else UndoStatus.ALREADY_UNDONE
            )
            results.append(UndoTrackResult(path, status))
            continue
        # Where the track is now: a renamed track is hashed under its new name, so a
        # rename plus a retag is held, not restored over.
        original = next(e for e in manifest.tracks if e.path == path)
        held = ta_hashes.changed_since(
            album / locator.rel_of(original),
            entry.before.file_sha256_before,
            after.get(path),
        )
        if held is not None:
            results.append(_held_result(entry, held))
            continue
        one = ts_undo.undo_run(album, run_dir, current, newest=newest, track=path)
        results.extend(one.results)
        if one.record_error is not None or one.interrupted:
            return UndoReport(
                manifest.run_id,
                newest,
                tuple(results),
                one.record_error,
                one.interrupted,
                (*one.not_reached, *paths[position + 1 :]),
            )
        current = ts_manifest.read_manifest(run_dir)
    return UndoReport(manifest.run_id, newest, tuple(results))


def undo_album_art(
    album: Path,
    run_id: str | None,
    acquire_lock: AcquireLock,
    *,
    pending: bool = False,
    announce: Callable[[str], None] | None = None,
) -> ArtUndoReport:
    """Undo the newest art run (or *run_id*) under the shared lock.

    With *pending*, the newest art run not fully undone instead
    (`ts_undo_state.select_undo_run`). *announce*, when given, is called with the
    chosen run's id once the peer check passes and its manifest is read, before
    anything is undone, so a run that cannot be read is never announced.
    """
    resolved = ak_album.resolve_album(album)
    with ak_album.album_lock(resolved, ART_LAYOUT, acquire=acquire_lock):
        run_dir = ts_undo_state.select_undo_run(
            resolved, run_id, ART_LAYOUT, pending=pending
        )
        ts_peer_runs.refuse_if_peer_newer(
            resolved,
            run_dir.name,
            ts_layout.TAGSMITH_LAYOUT,
            ts_layout.IDENTIFY_PEER_LAYOUT,
            include_genres=True,
        )
        newest = not ak_run_folders.newer_runs(resolved, run_dir.name, ART_LAYOUT)
        manifest = ts_manifest.read_manifest(run_dir)
        if announce is not None:
            announce(run_dir.name)
        pre = ta_media.save_pre_undo(resolved, run_dir, manifest)
        tracks = _undo_tracks(resolved, run_dir, manifest, newest=newest)
        # A track undo cut short (Ctrl-C, a record that failed) stops here: the
        # sidecars wait for the retry, so the album is never left half undone with its
        # sidecar already back to the old cover.
        cut_short = tracks.interrupted or tracks.record_error is not None
        sidecars = (
            SidecarUndo((), ())
            if cut_short
            else ta_sidecar.undo_sidecars(resolved, run_dir)
        )
        report = ArtUndoReport(tracks, sidecars)
        media_error = ta_media.record_undo_media(
            resolved,
            run_dir,
            pre,
            tracks,
            sidecars,
            whole=not report.has_errors,
        )
    return dataclasses.replace(report, media_error=media_error)
