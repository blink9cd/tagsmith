"""`apply`: lock, read, plan, back up, write each track, then the sidecar, then record.

Reading and planning happen inside the album lock, so a tag run cannot change the
tracks between the plan and the writes. Every written track is backed up first with
`ts_backup.back_up_tracks` under `ART_LAYOUT`, so `ts_undo` restores it byte for byte;
the sidecar has its own backup and record (`ta_sidecar`), made before the first track
is written and already naming the bytes the write will leave. So a run stopped at any
point (an error, Ctrl-C, a failed record) leaves a record `undo` can finish from. The
pictures of the cover before and after (`ta_media`) are saved then too, for a reader.

The sidecar is written only after every track succeeded, so a failed track leaves no
sidecar claiming the new cover, and the pending proposal is consumed only then too.
A refused plan changes nothing; a big mismatch writes its crop previews to
`.previews/`, never over a pending `.proposal/`. A run that succeeds spends them, so
it removes the previews it wrote.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_album
import ak_files
import ak_recorder
import ak_run_folders
import ta_embed
import ta_hashes
import ta_layout
import ta_media
import ta_plan
import ta_proposal
import ta_read
import ta_scan
import ta_sidecar
import ts_backup
import ts_manifest
import ts_run
from ak_album import AcquireLock
from ta_embed import TrackArtWrite
from ta_layout import ART_LAYOUT
from ta_media import CoverChange
from ta_plan import ApplyOptions, ApplyPlan
from ta_rules import ArtRules
from ta_sidecar import SidecarEntry
from ta_types import ArtError, RunTool, Which
from ts_errors import TagsmithError
from ts_records import (
    Manifest,
    ManifestTrack,
    MediaPair,
    OutcomeStatus,
    TrackOutcome,
)

#: What a track or sidecar write can raise that is recorded, not fatal to the run.
_WRITE_ERRORS = (ArtError, TagsmithError, OSError, ValueError)


@dataclass(frozen=True)
class ApplyWiring:
    """The seams `apply` uses."""

    acquire_lock: AcquireLock
    now: Callable[[], datetime]
    run: RunTool
    which: Which


@dataclass(frozen=True)
class ArtApplyReport:
    """What `apply` planned and did."""

    album: Path
    run_id: str | None
    dry_run: bool
    plan: ApplyPlan
    outcomes: tuple[tuple[str, TrackOutcome], ...] = ()
    sidecars: tuple[SidecarEntry, ...] = ()
    proposal_consumed: bool = False
    record_error: str | None = None
    interrupted: bool = False
    not_reached: tuple[str, ...] = ()
    sidecar_error: str | None = None
    proposal_error: str | None = None

    @property
    def has_errors(self) -> bool:
        """True when a track, the sidecar, or the record failed, or the run was cut short."""
        failed = any(o.status is OutcomeStatus.ERROR for _p, o in self.outcomes)
        stopped = self.interrupted or bool(self.not_reached)
        return (
            failed
            or stopped
            or self.record_error is not None
            or self.sidecar_error is not None
            or self.proposal_error is not None
        )

    def changed_paths(self, album: Path) -> tuple[str, ...]:
        """Absolute paths of the tracks this run changed; never a sidecar.

        The list feeds `tag_refresh`, which wants tracks only.
        """
        return tuple(
            str((album / rel).resolve())
            for rel, outcome in self.outcomes
            if outcome.status is OutcomeStatus.CHANGED
        )


@dataclass(frozen=True)
class _Planned:
    """A plan, the usable sidecars it was made against, and the cover's before and after."""

    plan: ApplyPlan
    present: tuple[str, ...]
    cover: CoverChange


@dataclass
class _Run:
    """What a run does to one album, so each stage is a short function."""

    album: Path
    run_dir: Path
    manifest: Manifest
    recorder: ak_recorder.RunRecorder[Manifest, ManifestTrack]
    plan: ApplyPlan
    index_of: dict[str, int]
    reached: list[tuple[str, TrackOutcome]]
    media: MediaPair = field(default_factory=MediaPair)
    hashes: dict[str, str] = field(default_factory=dict)
    interrupted: bool = False


def _plan(
    album: Path,
    rules: ArtRules,
    options: ApplyOptions,
    wiring: ApplyWiring,
    stage: Callable[[str], None] = ts_run.noop,
) -> _Planned:
    """Read the album and its proposal, and plan, naming each *stage* as it begins."""
    stage(ta_plan.CHECKING)
    art = ta_read.read_album(album, rules.sidecar_name)
    scan = ta_scan.scan_art(art, rules)
    proposal = (
        ta_proposal.read_proposal(album) if options.cover == ta_plan.CANDIDATE else None
    )
    stage(ta_plan.PREPARING)
    plan = ta_plan.plan_apply(
        scan, rules, options, proposal=proposal, run=wiring.run, which=wiring.which
    )
    return _Planned(
        plan,
        tuple(s.name for s in art.sidecars),
        ta_media.planned_change(art, plan),
    )


def write_previews(album: Path, previews: dict[str, bytes]) -> None:
    """Replace the album's `.previews/` with *previews*; refuse a linked folder."""
    folder = ta_layout.previews_dir(album)
    for candidate in (folder.parent, folder):
        if ak_run_folders.is_link_or_junction(candidate):
            raise ArtError(f"{candidate.name} is a link; previews would leave album")
    folder.parent.mkdir(exist_ok=True)
    folder.mkdir(exist_ok=True)
    for entry in folder.iterdir():
        if entry.is_file() and not ak_run_folders.is_link_or_junction(entry):
            entry.unlink()
    for name, data in previews.items():
        ak_files.write_confirmed(folder / name, data)


def _drop_previews(album: Path) -> None:
    """Remove previews written by a refused apply, ignoring links and folders."""
    folder = ta_layout.previews_dir(album)
    linked = any(ak_run_folders.is_link_or_junction(p) for p in (folder.parent, folder))
    if linked or not folder.is_dir():
        return
    try:
        for entry in folder.iterdir():
            if entry.is_file() and not ak_run_folders.is_link_or_junction(entry):
                entry.unlink()
        if not any(folder.iterdir()):
            folder.rmdir()
    except OSError:
        return


def describe_entry(entry: ManifestTrack) -> str:
    """One-line progress summary of a written track: its art changes, in art's words."""
    outcome = entry.after
    assert outcome is not None  # every recorded entry carries its outcome
    if outcome.status is OutcomeStatus.ERROR:
        return f"error: {outcome.error or 'failed'}"
    if outcome.status is OutcomeStatus.UNCHANGED:
        return "unchanged"
    if not outcome.consistency_changes:
        return "changed"
    return f"changed ({'; '.join(outcome.consistency_changes)})"


def _recorder(
    run_dir: Path,
    manifest: Manifest,
    track_count: int,
    progress: Callable[[str], None] | None,
    progress_out: Callable[[str], None] | None = None,
) -> ak_recorder.RunRecorder[Manifest, ManifestTrack]:
    """The run's recorder, writing the manifest after each track.

    *progress_out*, when given, receives the record's line and each track's count.
    """
    return ak_recorder.RunRecorder(
        run_dir=run_dir,
        layout=ART_LAYOUT,
        manifest=manifest,
        write_manifest=ts_manifest.write_manifest,
        record_outcome=ts_run.record_entry,
        mark_complete=ts_run.mark_complete,
        describe_outcome=describe_entry,
        track_count=track_count,
        run_id=manifest.run_id,
        progress=progress or ts_run.noop,
        track_path=lambda m, i: m.tracks[i].path,
        progress_out=progress_out,
    )


def _write_track(
    run: _Run, write: TrackArtWrite, entry: ManifestTrack
) -> ManifestTrack:
    """Write one track; an art or tag error becomes that track's recorded error.

    The track's new hash is recorded just before the replace (`ta_embed` calls back with
    the confirmed temporary file), so undo can tell this run's write from a later edit.
    A `HashRecordError` is not an error of the track: it escapes and stops the run.
    """
    if entry.after is not None:  # its backup failed: recorded, and never written
        return entry
    # back_up_tracks records `before` for each dirty track
    assert entry.before is not None

    def record(new_bytes: Path) -> None:
        ta_hashes.record_after(run.run_dir, run.hashes, write.rel_path, new_bytes)

    try:
        outcome = ta_embed.embed_track(
            run.album / write.rel_path, write, entry.before, record
        )
    except _WRITE_ERRORS as error:
        outcome = TrackOutcome(
            status=OutcomeStatus.ERROR, error=f"{type(error).__name__}: {error}"
        )
    return dataclasses.replace(entry, after=outcome)


def _write_tracks(run: _Run) -> None:
    """Write each planned track and record it, as `ts_run.apply_album` does."""
    for write in run.plan.writes:
        index = run.index_of[write.rel_path]
        applied: ManifestTrack | None = None
        try:
            with ak_album.deferred_interrupt():
                applied = _write_track(run, write, run.recorder.manifest.tracks[index])
        except ta_hashes.HashRecordError as error:
            run.recorder.record_error = str(error)
            return
        except KeyboardInterrupt:
            run.interrupted = True
        if applied is not None:
            assert applied.after is not None  # _write_track always sets it
            run.reached.append((applied.path, applied.after))
            if run.recorder.record(index, applied):
                run.interrupted = run.interrupted or run.recorder.interrupted
                return
        if run.interrupted:
            return


def _record_sidecar(run: _Run, entries: tuple[SidecarEntry, ...], name: str) -> None:
    """Save `media` and `notes` for the written sidecar *name*, the run not yet complete.

    A failure ends the run as a failed record: the sidecar itself was written.
    """
    run.recorder.manifest = ta_media.with_sidecar_media(
        run.recorder.manifest, run.media, name, entries
    )
    try:
        ts_manifest.write_manifest(run.run_dir, run.recorder.manifest)
    except ak_files.RECORD_ERRORS as error:
        run.recorder.record_error = f"could not record the sidecar {name}: {error}"


def _write_sidecar(
    run: _Run, entries: tuple[SidecarEntry, ...]
) -> tuple[tuple[SidecarEntry, ...], str | None]:
    """Write the planned sidecar; return its entries and why it failed (None if not).

    The run's record of it is saved before a held Ctrl-C is honored, since an
    interrupted run is never completed and would lose it.
    """
    assert run.plan.sidecar is not None  # the caller checked
    written = False
    try:
        with ak_album.deferred_interrupt():
            ta_sidecar.write_sidecars(run.album, run.run_dir, entries, run.plan.sidecar)
            written = True
            _record_sidecar(run, entries, run.plan.sidecar.name)
    except KeyboardInterrupt:
        run.interrupted = True
    except _WRITE_ERRORS as error:
        return (), f"{run.plan.sidecar.name}: {type(error).__name__}: {error}"
    return (entries if written else ()), None


@dataclass(frozen=True)
class _Finished:
    """What the end of a run did: the sidecars, the proposal, and what failed."""

    sidecars: tuple[SidecarEntry, ...] = ()
    consumed: bool = False
    sidecar_error: str | None = None
    proposal_error: str | None = None


def _finish(
    run: _Run, options: ApplyOptions, entries: tuple[SidecarEntry, ...]
) -> _Finished:
    """After the tracks: the sidecar, the proposal, then the record's end.

    Only a run whose every track succeeded writes the sidecar or consumes the proposal.
    A proposal that cannot be moved is its own error: every write succeeded, so the
    run is still completed.
    """
    failed = any(o.status is OutcomeStatus.ERROR for _p, o in run.reached)
    sound = not (run.interrupted or failed or run.recorder.record_error)
    written: tuple[SidecarEntry, ...] = ()
    sidecar_error: str | None = None
    if sound and run.plan.sidecar is not None:
        written, sidecar_error = _write_sidecar(run, entries)
    consumed, proposal_error = False, None
    if sound and not run.interrupted and sidecar_error is None:
        consumed, proposal_error = _consume(run, options)
    if not run.interrupted and run.recorder.record_error is None:
        run.recorder.complete()
        run.interrupted = run.interrupted or run.recorder.interrupted
    return _Finished(written, consumed, sidecar_error, proposal_error)


def _consume(run: _Run, options: ApplyOptions) -> tuple[bool, str | None]:
    """Move the applied proposal into the run folder: whether it moved, and why not."""
    if options.cover != ta_plan.CANDIDATE:
        return False, None
    try:
        return ta_proposal.consume_proposal(run.album, run.run_dir), None
    except OSError as error:
        return False, f"could not keep the proposal in {run.run_dir}: {error}"


def _not_reached(run: _Run) -> tuple[str, ...]:
    """The planned tracks no outcome was recorded for."""
    reached = {rel for rel, _o in run.reached}
    return tuple(w.rel_path for w in run.plan.writes if w.rel_path not in reached)


def _begin(
    album: Path,
    rules: ArtRules,
    planned: _Planned,
    wiring: ApplyWiring,
    progress: Callable[[str], None] | None,
    progress_out: Callable[[str], None] | None = None,
) -> _Run:
    """Back up every track the plan writes and open the run's record."""
    found = ak_album.discover_tracks(album, ART_LAYOUT)
    by_rel = {ak_album.album_relative(album, p): p for p in found.tracks}
    dirty = frozenset(by_rel[w.rel_path] for w in planned.plan.writes)
    run_dir, manifest = ts_backup.back_up_tracks(
        album, found.tracks, dirty, rules.digest, wiring.now(), layout=ART_LAYOUT
    )
    index_of = {t.path: i for i, t in enumerate(manifest.tracks)}
    recorder = _recorder(run_dir, manifest, len(found.tracks), progress, progress_out)
    return _Run(album, run_dir, manifest, recorder, planned.plan, index_of, [])


def _prepare(
    run: _Run, planned: _Planned
) -> tuple[tuple[SidecarEntry, ...], str | None]:
    """Back up the sidecars and save the cover's pictures; return why not, if not.

    Nothing in the album has changed yet, so a failure here ends the run with every
    track and sidecar as it was. The pictures are recorded with the first changed track.
    """
    entries: tuple[SidecarEntry, ...] = ()
    if planned.plan.sidecar is not None:
        try:
            entries = ta_sidecar.back_up_sidecars(
                run.album, run.run_dir, planned.plan.sidecar, planned.present
            )
        except _WRITE_ERRORS as error:
            return (), f"could not back up the sidecar: {type(error).__name__}: {error}"
    try:
        run.media = ta_media.save_apply_media(run.run_dir, planned.cover, entries)
    except _WRITE_ERRORS as error:
        return (), f"could not save the cover pictures: {type(error).__name__}: {error}"
    run.recorder.finalize_manifest = functools.partial(
        ta_media.with_track_media, media=run.media
    )
    return entries, None


def _run_apply(
    album: Path,
    rules: ArtRules,
    options: ApplyOptions,
    planned: _Planned,
    wiring: ApplyWiring,
    progress: Callable[[str], None] | None,
    progress_out: Callable[[str], None] | None = None,
) -> ArtApplyReport:
    """Back up, write, and record one album's planned changes."""
    run = _begin(album, rules, planned, wiring, progress, progress_out)
    entries, failure = _prepare(run, planned)
    if failure is not None:
        return ArtApplyReport(
            album,
            run.manifest.run_id,
            False,
            planned.plan,
            record_error=failure,
            not_reached=_not_reached(run),
        )
    run.recorder.announce_record()
    _write_tracks(run)
    done = _finish(run, options, entries)
    return ArtApplyReport(
        album,
        run.manifest.run_id,
        False,
        planned.plan,
        outcomes=tuple(run.reached),
        sidecars=done.sidecars,
        proposal_consumed=done.consumed,
        record_error=run.recorder.record_error,
        interrupted=run.interrupted,
        not_reached=_not_reached(run),
        sidecar_error=done.sidecar_error,
        proposal_error=done.proposal_error,
    )


def apply_album_art(
    album: Path,
    rules: ArtRules,
    options: ApplyOptions,
    wiring: ApplyWiring,
    *,
    dry_run: bool,
    progress: Callable[[str], None] | None = None,
    progress_out: Callable[[str], None] | None = None,
) -> ArtApplyReport:
    """Plan *album*'s art changes and, unless *dry_run*, make them under the lock.

    *progress* receives each track's line; *progress_out*, when given, receives each of
    `ta_plan.STAGES` as it begins, then the record's ``backup:`` line before the first track and
    ``track <n> of <total>`` after each, as `ak_recorder.RunRecorder` sends them. A
    refused plan makes no run, so it sends the stages alone, and a dry run nothing.
    """
    resolved = ak_album.resolve_album(album)
    if dry_run:
        return ArtApplyReport(
            resolved, None, True, _plan(resolved, rules, options, wiring).plan
        )
    with ak_album.album_lock(resolved, ART_LAYOUT, acquire=wiring.acquire_lock):
        planned = _plan(resolved, rules, options, wiring, progress_out or ts_run.noop)
        if planned.plan.previews:
            write_previews(resolved, planned.plan.preview_files)
        if planned.plan.refusal is not None or not planned.plan.needs_change:
            return ArtApplyReport(resolved, None, False, planned.plan)
        report = _run_apply(
            resolved, rules, options, planned, wiring, progress, progress_out
        )
        if not report.has_errors:
            _drop_previews(resolved)
        return report
