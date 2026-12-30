"""Atomic ID3v2.4 release application for `tagsmith identify`.

Resolves a release from `--mbid`, `--candidate <index>`, or `proposal.selected_index`,
refuses cleanly on track count mismatch before creating any run folder, snapshots raw
ID3v2 head + APEv2/ID3v1 tail under `.tagsmith-identify/<run-id>/tags/`, writes
ID3v2.4 frames via `ti_frames` while preserving audio bytes and raw APEv2/ID3v1 tails
verbatim, verifies `audio_sha256`, records `track-hashes.json` and `manifest.json`,
optionally renames tracks in-place, and removes `.proposal/` on success.
"""

from __future__ import annotations

import dataclasses
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Final

import ti_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ak_album
import ak_files
import ak_recorder
import ik_clients
import ik_models
import ti_frames
import ti_proposal
import ts_apply
import ts_backup
import ts_hashes
import ts_manifest
import ts_run
import ts_tag_slice
from ak_album import AcquireLock
from ti_config import IdentifySettings
from ti_frames import FrameContext
from ti_proposal import IDENTIFY_LAYOUT
from ts_errors import ConfigError, TagsmithError
from ts_records import Manifest, ManifestTrack, OutcomeStatus, TrackBefore, TrackOutcome
from ts_rules import Rules

DEFAULT_USER_AGENT: Final = "tagsmith/0.1.0"
_Pair = tuple[ik_models.TrackProbe, ik_models.ReleaseTrack]


@dataclass(frozen=True)
class ApplyWiring:
    """Injectable seams for `apply_release`."""

    acquire_lock: AcquireLock
    now: Callable[[], datetime]
    fetch_fn: ik_clients.FetchFn | None = None
    sleep_fn: ik_clients.SleepFn | None = None
    user_agent: str = DEFAULT_USER_AGENT


@dataclass(frozen=True)
class IdentifyApplyReport:
    """Outcome of applying (or previewing) a release onto an album."""

    album: Path
    run_id: str | None
    dry_run: bool
    release: ik_models.ReleaseCandidate
    outcomes: tuple[tuple[str, TrackOutcome], ...]
    renamed: tuple[tuple[str, str], ...] = ()
    record_error: str | None = None
    interrupted: bool = False
    not_reached: tuple[str, ...] = ()
    proposal_cleared: bool = False
    refusal: str | None = None

    @property
    def has_errors(self) -> bool:
        """True when any track errored during backup or apply."""
        return any(o.status is OutcomeStatus.ERROR for _, o in self.outcomes)

    def changed_paths(self, album: Path) -> tuple[str, ...]:
        """Absolute final paths (renamed names included) of tracks modified on disk."""
        moved = dict(self.renamed)
        return tuple(
            str((album / moved.get(rel, rel)).resolve())
            for rel, o in self.outcomes
            if o.status is OutcomeStatus.CHANGED
        )


def _describe(entry: ManifestTrack) -> str:
    """Return one-line progress text for *entry*."""
    assert entry.after is not None  # every recorded entry carries an outcome
    if entry.after.status is OutcomeStatus.ERROR:
        return f"error: {entry.after.error or 'failed'}"
    if entry.after.status is OutcomeStatus.UNCHANGED:
        return "unchanged"
    return f"changed ({len(entry.after.consistency_changes)} update(s))"


def _resolve_release(
    album: Path,
    *,
    mbid: str | None,
    candidate_index: int | None,
    wiring: ApplyWiring,
    expected_mbid: str | None = None,
) -> ik_models.ReleaseCandidate:
    """Resolve target release from `--mbid` or `.proposal/proposal.json`."""
    if mbid is not None:
        try:
            return ik_clients.fetch_musicbrainz_release(
                mbid,
                user_agent=wiring.user_agent,
                fetch_fn=wiring.fetch_fn,
                sleep_fn=wiring.sleep_fn,
            )
        except (ValueError, ik_clients.IdentifyClientError) as err:
            raise TagsmithError(f"cannot fetch release {mbid}: {err}") from err
    proposal = ti_proposal.load_proposal(album)
    if proposal is None or not proposal.candidates:
        raise TagsmithError("no proposal found; run --mode find first")
    idx = proposal.selected_index if candidate_index is None else candidate_index
    if not (0 <= idx < len(proposal.candidates)):
        raise ConfigError(
            f"--candidate {idx} out of range (0..{len(proposal.candidates) - 1})"
        )
    chosen = proposal.candidates[idx]
    if expected_mbid is not None and (
        chosen.mbid.strip().lower() != expected_mbid.strip().lower()
    ):
        raise TagsmithError(
            f"proposal changed since pre-check: expected {expected_mbid}, got {chosen.mbid}"
        )
    return chosen


def _write_one_track(
    path: Path,
    before: TrackBefore,
    ctx: FrameContext,
    track: ik_models.ReleaseTrack,
    before_replace: Callable[[Path], None],
) -> TrackOutcome:
    """Write ID3v2.4 frames while keeping audio and raw tail byte-exact."""
    temp_path = ts_apply.temp_copy_path(path)
    spliced: Path | None = None
    try:
        orig_tail = ts_tag_slice.read_tail_bytes(path, ts_tag_slice.slice_mp3(path))
        ts_apply.copy_to_temp(path, temp_path)
        id3 = ts_apply.load_tag(temp_path, path.name, allow_missing=True)
        changes = ti_frames.apply_release_frames(id3, ctx, track)
        if not changes:
            temp_path.unlink(missing_ok=True)
            return TrackOutcome(status=OutcomeStatus.UNCHANGED)
        id3.save(temp_path, v2_version=4, v23_sep=None)
        ts_apply.fsync_file(temp_path)
        spliced = ts_apply.temp_copy_path(path)
        new_slice = ts_tag_slice.slice_mp3(temp_path)
        new_head = ts_tag_slice.read_head_bytes(temp_path, new_slice)
        ts_tag_slice.splice_mp3(temp_path, new_slice, new_head, orig_tail, spliced)
        ts_apply.verify_audio(spliced, before, path.name)
        before_replace(spliced)
        os.replace(spliced, path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        if spliced is not None:
            spliced.unlink(missing_ok=True)
        raise
    temp_path.unlink(missing_ok=True)
    ak_files.sync_folder(path.parent)
    detail = tuple(changes)
    return TrackOutcome(
        OutcomeStatus.CHANGED, consistency_changes=detail, changes=detail
    )


def _apply_one_entry(
    album: Path,
    run_dir: Path,
    hashes: dict[str, str],
    entry: ManifestTrack,
    ctx: FrameContext,
    track: ik_models.ReleaseTrack,
) -> ManifestTrack:
    """Apply tags and optional in-place rename for one manifest entry."""
    if entry.after is not None:
        return entry
    assert entry.before is not None  # guaranteed by ts_backup
    path = album / entry.path
    try:
        outcome = _write_one_track(
            path,
            entry.before,
            ctx,
            track,
            lambda tmp: ts_hashes.record_after(run_dir, hashes, entry.path, tmp),
        )
    except ts_hashes.HashRecordError:
        raise
    except Exception as error:
        err = TrackOutcome(
            OutcomeStatus.ERROR, error=f"{type(error).__name__}: {error}"
        )
        return dataclasses.replace(entry, after=err)
    new_name, note = ti_frames.planned_rename(path.name, ctx, track)
    renamed_to: str | None = None
    changed = False
    if new_name is not None:
        try:
            ts_apply.rename_track(path, new_name)
            renamed_to = PurePosixPath(entry.path).with_name(new_name).as_posix()
            note = f"renamed to {renamed_to}"
            changed = True
            try:
                ak_files.sync_folder(path.parent)
            except OSError as error:
                note = f"{note}; folder sync failed: {error}"
        except (OSError, ValueError) as error:
            note = f"rename to {new_name} refused: {error}"
    if note is not None:
        noted = (*outcome.consistency_changes, note)
        outcome = dataclasses.replace(
            outcome,
            status=OutcomeStatus.CHANGED if changed else outcome.status,
            consistency_changes=noted,
            changes=noted,
        )
    return dataclasses.replace(entry, after=outcome, renamed_to=renamed_to)


def _align_or_refuse(
    album: Path, release: ik_models.ReleaseCandidate, *, dry_run: bool
) -> tuple[list[_Pair] | None, IdentifyApplyReport | None]:
    """Discover MP3s and align against *release*; return refusal on count mismatch."""
    found = ak_album.discover_tracks(album, IDENTIFY_LAYOUT)
    allowed = frozenset(p.relative_to(album).as_posix() for p in found.tracks)
    probes = ti_proposal.probe_mp3_album(album, allowed_paths=allowed)
    pairs = ti_proposal.align_tracks(probes, release)
    if pairs is not None:
        return pairs, None
    msg = (
        f"track count mismatch: album has {len(probes)} track(s), "
        f"release {release.mbid} has {len(release.tracks)}"
    )
    return None, IdentifyApplyReport(album, None, dry_run, release, (), refusal=msg)


def _preview_pairs(
    album: Path, pairs: list[_Pair], ctx: FrameContext
) -> IdentifyApplyReport:
    """Build a dry-run `IdentifyApplyReport` without modifying disk."""
    outcomes: list[tuple[str, TrackOutcome]] = []
    renamed: list[tuple[str, str]] = []
    for probe, track in pairs:
        path = album / probe.path
        try:
            id3 = ts_apply.load_tag(path, path.name, allow_missing=True)
            changes = ti_frames.apply_release_frames(id3, ctx, track)
            new_name, skip_note = ti_frames.planned_rename(path.name, ctx, track)
        except Exception as error:
            outcomes.append(
                (
                    probe.path,
                    TrackOutcome(
                        OutcomeStatus.ERROR,
                        error=f"{type(error).__name__}: {error}",
                    ),
                )
            )
            continue
        if skip_note is not None:
            changes.append(skip_note)
        if new_name is not None:
            dest_rel = PurePosixPath(probe.path).with_name(new_name).as_posix()
            changes.append(f"rename to {dest_rel}")
            renamed.append((probe.path, dest_rel))
        status = OutcomeStatus.CHANGED if changes else OutcomeStatus.UNCHANGED
        detail = tuple(changes)
        outcomes.append(
            (
                probe.path,
                TrackOutcome(status, consistency_changes=detail, changes=detail),
            )
        )
    return IdentifyApplyReport(
        album, None, True, ctx.release, tuple(outcomes), renamed=tuple(renamed)
    )


def _run_batch(
    album: Path,
    run_dir: Path,
    recorder: ak_recorder.RunRecorder[Manifest, ManifestTrack],
    pairs: list[_Pair],
    ctx: FrameContext,
) -> tuple[list[tuple[str, TrackOutcome]], list[tuple[str, str]], bool]:
    """Start hash record, write each track in order, and complete the manifest."""
    reached: list[tuple[str, TrackOutcome]] = []
    renamed: list[tuple[str, str]] = []
    interrupted = False
    try:
        hashes = ts_hashes.start_record(run_dir)
    except ts_hashes.HashRecordError as error:
        recorder.record_error = str(error)
        return reached, renamed, False
    for index, (_probe, track) in enumerate(pairs):
        applied: ManifestTrack | None = None
        try:
            with ak_album.deferred_interrupt():
                applied = _apply_one_entry(
                    album, run_dir, hashes, recorder.manifest.tracks[index], ctx, track
                )
        except ts_hashes.HashRecordError as error:
            recorder.record_error = str(error)
            return reached, renamed, False
        except KeyboardInterrupt:
            interrupted = True
        if applied is not None:
            assert applied.after is not None  # _apply_one_entry always sets it
            reached.append((applied.path, applied.after))
            if applied.renamed_to is not None:
                renamed.append((applied.path, applied.renamed_to))
            if recorder.record(index, applied):
                return reached, renamed, interrupted or recorder.interrupted
        if interrupted:
            return reached, renamed, True
    recorder.complete()
    return reached, renamed, recorder.interrupted


def _should_clear_proposal(album: Path, mbid: str) -> bool:
    """Return True when the applied release matches a candidate in `.proposal/`."""
    try:
        proposal = ti_proposal.load_proposal(album)
    except ConfigError:
        return False
    if proposal is None:
        return False
    wanted = mbid.strip().lower()
    return any(cand.mbid.strip().lower() == wanted for cand in proposal.candidates)


def apply_release(
    album: Path,
    *,
    rules: Rules,
    settings: IdentifySettings,
    wiring: ApplyWiring,
    dry_run: bool,
    mbid: str | None = None,
    candidate_index: int | None = None,
    expected_mbid: str | None = None,
    progress: Callable[[str], None] | None = None,
    progress_out: Callable[[str], None] | None = None,
) -> IdentifyApplyReport:
    """Apply a MusicBrainz release to *album* with backup, verification, and undo."""
    resolved = ak_album.resolve_album(album)
    if dry_run or mbid is not None:
        rel = _resolve_release(
            resolved,
            mbid=mbid,
            candidate_index=candidate_index,
            wiring=wiring,
            expected_mbid=expected_mbid,
        )
        ctx = FrameContext(
            rel,
            ti_proposal.disc_track_totals(rel),
            ti_proposal.release_disc_count(rel),
            rules,
            settings,
        )
        if dry_run:
            pairs, refusal = _align_or_refuse(resolved, rel, dry_run=True)
            return refusal or _preview_pairs(resolved, pairs or [], ctx)

    proposal_cleared = False
    with ak_album.album_lock(resolved, IDENTIFY_LAYOUT, acquire=wiring.acquire_lock):
        if mbid is None:
            rel = _resolve_release(
                resolved,
                mbid=None,
                candidate_index=candidate_index,
                wiring=wiring,
                expected_mbid=expected_mbid,
            )
            ctx = FrameContext(
                rel,
                ti_proposal.disc_track_totals(rel),
                ti_proposal.release_disc_count(rel),
                rules,
                settings,
            )
        pairs, refusal = _align_or_refuse(resolved, rel, dry_run=False)
        if refusal is not None:
            return refusal
        assert pairs is not None
        paths = [resolved / p.path for p, _ in pairs]
        run_dir, manifest = ts_backup.back_up_tracks(
            resolved,
            paths,
            frozenset(paths),
            settings.digest(),
            wiring.now(),
            layout=IDENTIFY_LAYOUT,
        )
        rec: ak_recorder.RunRecorder[Manifest, ManifestTrack] = ak_recorder.RunRecorder(
            run_dir=run_dir,
            layout=IDENTIFY_LAYOUT,
            manifest=manifest,
            write_manifest=ts_manifest.write_manifest,
            record_outcome=ts_run.record_entry,
            mark_complete=ts_run.mark_complete,
            describe_outcome=_describe,
            track_count=len(pairs),
            run_id=manifest.run_id,
            progress=progress or ts_run.noop,
            progress_out=progress_out,
            track_path=lambda m, i: m.tracks[i].path,
        )
        rec.announce_record()
        reached, renamed, interrupted = _run_batch(resolved, run_dir, rec, pairs, ctx)
        has_err = any(o.status is OutcomeStatus.ERROR for _, o in reached)
        if (
            not has_err
            and not interrupted
            and rec.record_error is None
            and _should_clear_proposal(resolved, rel.mbid)
        ):
            proposal_cleared = ti_proposal.clear_proposal(resolved)

    done = {r for r, _ in reached}
    not_reached = tuple(p.path for p, _ in pairs if p.path not in done)
    return IdentifyApplyReport(
        resolved,
        manifest.run_id,
        False,
        rel,
        tuple(reached),
        tuple(renamed),
        rec.record_error,
        interrupted,
        not_reached,
        proposal_cleared,
    )
