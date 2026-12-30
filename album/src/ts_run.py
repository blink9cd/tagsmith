"""Per-album orchestrator for `scan` and `apply` modes.

`scan_album` inspects an album read-only without taking locks or creating `.tagsmith/`.
`apply_album` inspects tracks, supports `--dry-run` (no lock, no backup), skips backup
creation when zero tracks need changes, and otherwise locks the album, snapshots raw
tag bytes via `ts_backup`, applies each track atomically (and renames it when the rules
opt in) via `ts_apply.apply_manifest_track`, and records each track's whole manifest
entry through `ak_recorder.RunRecorder`.

Both modes inspect every track of the album (`ts_inspect.inspect_album`), even when
`--track` selects one (ruling R19): the album-wide consistency checks judge only the
tracks they are given, so a single-track inspection would misjudge totals and gaps.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_album
import ak_recorder
import ts_apply
import ts_backup
import ts_hashes
import ts_inspect
import ts_manifest
from ak_album import AcquireLock
from ts_changes import format_tag_changes
from ts_inspect import AlbumPlan, TrackPlan
from ts_layout import TAGSMITH_LAYOUT
from ts_records import (
    CharChange,
    Manifest,
    ManifestTrack,
    OutcomeStatus,
    RunState,
    TrackOutcome,
)
from ts_rules import Rules


@dataclass(frozen=True)
class ScanReport:
    """Read-only inspection summary for an album."""

    album: Path
    rules_digest: str
    plans: tuple[TrackPlan, ...]
    skipped_links: tuple[Path, ...] = ()
    notices: tuple[str, ...] = ()

    @property
    def dirty_count(self) -> int:
        """Number of tracks with at least one planned change."""
        return sum(plan.needs_change for plan in self.plans)

    @property
    def clean_count(self) -> int:
        """Number of tracks with no planned changes."""
        return len(self.plans) - self.dirty_count

    @property
    def has_changes(self) -> bool:
        """True when at least one track has planned changes."""
        return self.dirty_count > 0


@dataclass(frozen=True)
class ApplyReport:
    """Outcome of an `apply` (or `apply --dry-run`) pass over an album.

    `renamed` maps a track's original album-relative path to where an opt-in rename
    put it (in a dry run, where it would go); `notices` are the album-level notices.
    """

    album: Path
    run_id: str | None
    dry_run: bool
    rules_digest: str
    plans: tuple[TrackPlan, ...]
    outcomes: tuple[tuple[str, TrackOutcome], ...]
    skipped_links: tuple[Path, ...] = ()
    record_error: str | None = None
    interrupted: bool = False
    not_reached: tuple[str, ...] = ()
    renamed: tuple[tuple[str, str], ...] = ()
    notices: tuple[str, ...] = ()

    @property
    def has_errors(self) -> bool:
        """True when any track errored during backup or apply."""
        return any(
            outcome.status is OutcomeStatus.ERROR for _, outcome in self.outcomes
        )

    def changed_paths(self, album: Path) -> tuple[str, ...]:
        """Absolute final paths (renamed names included) of tracks this apply changed."""
        moved = dict(self.renamed)
        return tuple(
            str((album / moved.get(rel, rel)).resolve())
            for rel, outcome in self.outcomes
            if outcome.status is OutcomeStatus.CHANGED
        )


def noop(_line: str) -> None:
    """Default no-op progress callback."""


def record_entry(manifest: Manifest, index: int, entry: ManifestTrack) -> Manifest:
    """Return *manifest* with track *index* replaced by its applied *entry*.

    The whole entry is recorded, so a rename's `renamed_to` reaches the manifest
    alongside the `after` outcome.
    """
    tracks = list(manifest.tracks)
    tracks[index] = entry
    return dataclasses.replace(manifest, tracks=tuple(tracks))


def mark_complete(manifest: Manifest) -> Manifest:
    """Return *manifest* marked `RunState.COMPLETE`."""
    return dataclasses.replace(manifest, state=RunState.COMPLETE)


def describe_entry(entry: ManifestTrack) -> str:
    """One-line progress summary for an applied *entry*."""
    assert entry.after is not None  # every recorded entry carries its outcome
    return describe_outcome(entry.after)


def describe_outcome(outcome: TrackOutcome) -> str:
    """One-line progress summary for *outcome*."""
    if outcome.status is OutcomeStatus.ERROR:
        return f"error: {outcome.error or 'failed'}"
    if outcome.status is OutcomeStatus.UNCHANGED:
        return "unchanged"
    parts: list[str] = []
    if outcome.removed_frames:
        parts.append(f"-{len(outcome.removed_frames)} frame(s)")
    if outcome.char_changes:
        parts.append(f"{len(outcome.char_changes)} char fold(s)")
    if outcome.consistency_changes:
        parts.append(f"{len(outcome.consistency_changes)} consistency change(s)")
    return f"changed ({', '.join(parts)})"


def _dry_consistency_changes(plan: TrackPlan) -> tuple[str, ...]:
    """Describe the Entry 1B writes *plan* would make, as the manifest would note them."""
    consistency = plan.consistency
    if consistency is None:
        return ()
    changes = [update.describe() for update in consistency.updates]
    if consistency.write_tag_version:
        changes.extend(consistency.tag_version.findings)
    if consistency.rename_to is not None:
        changes.append(f"rename to {consistency.rename_to}")
    return tuple(changes)


def _dry_outcome(plan: TrackPlan) -> TrackOutcome:
    """Build the preview `TrackOutcome` for a dry-run pass without mutating disk."""
    if not plan.needs_change:
        return TrackOutcome(status=OutcomeStatus.UNCHANGED)
    char_changes = tuple(
        CharChange(c.frame_key, c.before, c.after) for c in plan.changed_checks
    )
    consistency_changes = _dry_consistency_changes(plan)
    rename_to = plan.consistency.rename_to if plan.consistency is not None else None
    return TrackOutcome(
        status=OutcomeStatus.CHANGED,
        removed_frames=plan.removed_keys,
        char_changes=char_changes,
        consistency_changes=consistency_changes,
        changes=format_tag_changes(
            plan.removed_keys, char_changes, consistency_changes, rename_to
        ),
    )


def _planned_renames(
    album: Path, plans: tuple[TrackPlan, ...]
) -> tuple[tuple[str, str], ...]:
    """Return (original, renamed) album-relative paths for every planned rename."""
    renamed = []
    for plan in plans:
        target = plan.consistency.rename_to if plan.consistency is not None else None
        if target is not None:
            rel = plan.path.relative_to(album)
            renamed.append((rel.as_posix(), rel.with_name(target).as_posix()))
    return tuple(renamed)


def _inspect_selected(
    album: Path, found: ak_album.Discovery, track: Path | None, rules: Rules
) -> tuple[tuple[Path, ...], AlbumPlan]:
    """Select the tracks to act on, and inspect the whole album (ruling R19)."""
    selected = ak_album.track_selection(album, found, track)
    return selected, ts_inspect.inspect_album(album, found.tracks, rules)


def _plans_for(
    selected: tuple[Path, ...], album_plan: AlbumPlan
) -> tuple[TrackPlan, ...]:
    """Return *album_plan*'s plans for the *selected* tracks, in their order."""
    by_path = {plan.path: plan for plan in album_plan.plans}
    return tuple(by_path[mp3] for mp3 in selected)


def scan_album(album: Path, rules: Rules, *, track: Path | None = None) -> ScanReport:
    """Inspect *album* (or one *track*) under *rules* without mutating disk."""
    resolved = ak_album.resolve_album(album)
    found = ak_album.discover_tracks(resolved, TAGSMITH_LAYOUT)
    selected, album_plan = _inspect_selected(resolved, found, track, rules)
    return ScanReport(
        album=resolved,
        rules_digest=rules.digest,
        plans=_plans_for(selected, album_plan),
        skipped_links=found.links,
        notices=album_plan.consistency.notices,
    )


@dataclass
class _Applying:
    """One apply's run folder, its recorder, its hash record, and what it reached."""

    album: Path
    run_dir: Path
    recorder: ak_recorder.RunRecorder[Manifest, ManifestTrack]
    hashes: dict[str, str] = dataclasses.field(default_factory=dict)
    reached: list[tuple[str, TrackOutcome]] = dataclasses.field(default_factory=list)
    renamed: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    interrupted: bool = False


def _apply_one(run: _Applying, plan: TrackPlan, index: int) -> ManifestTrack:
    """Apply track *index* through `ts_apply.apply_manifest_track`, isolating errors.

    Returns the whole updated manifest entry (its `after` outcome and any
    `renamed_to`); an exception becomes an `ERROR` outcome on the unchanged entry.
    The new bytes' hash is recorded just before the replace (`ts_hashes`), so undo can
    tell this run's write from a later edit; a `HashRecordError` is not the track's
    error, so it escapes and stops the run.
    """
    track_entry = run.recorder.manifest.tracks[index]
    if track_entry.after is not None:
        return track_entry
    assert track_entry.before is not None  # guaranteed by ts_backup

    def record(new_bytes: Path) -> None:
        ts_hashes.record_after(run.run_dir, run.hashes, track_entry.path, new_bytes)

    try:
        return ts_apply.apply_manifest_track(run.album, track_entry, plan, record)
    except ts_hashes.HashRecordError:
        raise
    except Exception as error:
        failed = TrackOutcome(
            status=OutcomeStatus.ERROR,
            error=f"{type(error).__name__}: {error}",
        )
        return dataclasses.replace(track_entry, after=failed)


def _apply_selected(run: _Applying, plans: list[TrackPlan]) -> None:
    """Start the hash record, then apply and record each track in order.

    Stops at a Ctrl-C, at a manifest that cannot be written, and at a hash that cannot
    be recorded (`ts_hashes.HashRecordError`, kept as the run's record error).
    """
    recorder = run.recorder
    try:
        run.hashes = ts_hashes.start_record(run.run_dir)
    except ts_hashes.HashRecordError as error:
        recorder.record_error = str(error)
        return
    for index, plan in enumerate(plans):
        applied: ManifestTrack | None = None
        try:
            with ak_album.deferred_interrupt():
                applied = _apply_one(run, plan, index)
        except ts_hashes.HashRecordError as error:
            recorder.record_error = str(error)
            return
        except KeyboardInterrupt:
            run.interrupted = True
        if applied is not None:
            assert applied.after is not None  # _apply_one always sets it
            run.reached.append((applied.path, applied.after))
            if applied.renamed_to is not None:
                run.renamed.append((applied.path, applied.renamed_to))
            if recorder.record(index, applied):
                run.interrupted = run.interrupted or recorder.interrupted
                return
        if run.interrupted:
            return


def apply_album(
    album: Path,
    rules: Rules,
    *,
    dry_run: bool,
    acquire_lock: AcquireLock,
    started: datetime,
    track: Path | None = None,
    progress: Callable[[str], None] | None = None,
    progress_out: Callable[[str], None] | None = None,
) -> ApplyReport:
    """Inspect, back up, and apply *rules* to *album* (or one *track*)."""
    resolved = ak_album.resolve_album(album)
    found = ak_album.discover_tracks(resolved, TAGSMITH_LAYOUT)
    selected, album_plan = _inspect_selected(resolved, found, track, rules)
    plans = _plans_for(selected, album_plan)
    plans_by_path = dict(zip(selected, plans, strict=True))
    notices = album_plan.consistency.notices

    if dry_run or not any(plan.needs_change for plan in plans):
        outcomes = tuple(
            (mp3.relative_to(resolved).as_posix(), _dry_outcome(plan))
            for mp3, plan in zip(selected, plans, strict=True)
        )
        return ApplyReport(
            album=resolved,
            run_id=None,
            dry_run=dry_run,
            rules_digest=rules.digest,
            plans=plans,
            outcomes=outcomes,
            skipped_links=found.links,
            renamed=_planned_renames(resolved, plans) if dry_run else (),
            notices=notices,
        )

    with ak_album.album_lock(resolved, TAGSMITH_LAYOUT, acquire=acquire_lock):
        found = ak_album.discover_tracks(resolved, TAGSMITH_LAYOUT)
        selected, album_plan = _inspect_selected(resolved, found, track, rules)
        plans = _plans_for(selected, album_plan)
        plans_by_path = dict(zip(selected, plans, strict=True))
        notices = album_plan.consistency.notices
        if not any(plan.needs_change for plan in plans):
            outcomes = tuple(
                (mp3.relative_to(resolved).as_posix(), _dry_outcome(plan))
                for mp3, plan in zip(selected, plans, strict=True)
            )
            return ApplyReport(
                album=resolved,
                run_id=None,
                dry_run=False,
                rules_digest=rules.digest,
                plans=plans,
                outcomes=outcomes,
                skipped_links=found.links,
                renamed=(),
                notices=notices,
            )
        run_dir, manifest = ts_backup.back_up_album(
            resolved, selected, plans_by_path, rules, started
        )
        recorder: ak_recorder.RunRecorder[Manifest, ManifestTrack] = (
            ak_recorder.RunRecorder(
                run_dir=run_dir,
                layout=TAGSMITH_LAYOUT,
                manifest=manifest,
                write_manifest=ts_manifest.write_manifest,
                record_outcome=record_entry,
                mark_complete=mark_complete,
                describe_outcome=describe_entry,
                track_count=len(selected),
                run_id=manifest.run_id,
                progress=progress or noop,
                progress_out=progress_out,
                track_path=lambda m, i: m.tracks[i].path,
            )
        )
        recorder.announce_record()
        run = _Applying(resolved, run_dir, recorder)
        _apply_selected(run, [plans_by_path[mp3] for mp3 in selected])
        if not run.interrupted and recorder.record_error is None:
            recorder.complete()
            run.interrupted = recorder.interrupted
    reached, renamed, interrupted = run.reached, run.renamed, run.interrupted

    reached_paths = {rel for rel, _ in reached}
    not_reached = tuple(
        mp3.relative_to(resolved).as_posix()
        for mp3 in selected
        if mp3.relative_to(resolved).as_posix() not in reached_paths
    )
    return ApplyReport(
        album=resolved,
        run_id=manifest.run_id,
        dry_run=False,
        rules_digest=rules.digest,
        plans=plans,
        outcomes=tuple(reached),
        skipped_links=found.links,
        record_error=recorder.record_error,
        interrupted=interrupted,
        not_reached=not_reached,
        renamed=tuple(renamed),
        notices=notices,
    )
