"""Offline apply sweep over existing `.tagsmith-identify/.proposal/proposal.json` files.

Enforces the two-phase safety contract:
- Refuses with `ConfigError` (exit 2) unless `[identify].auto_apply = true` in
  `rules.toml` OR `--auto-apply` is explicitly supplied.
- Never touches the network: passes a hard-failing `fetch_fn` into `ti_apply.apply_release`.
- Applies only clear winners where `auto_pick_mbid` is non-null, leaving ambiguous or
  low-confidence proposals untouched.
"""

from __future__ import annotations

import dataclasses
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import tis_located  # noqa: F401 - puts identify, sweep, album, and shared libs on path
import ak_changed
import ak_sweep_base
import ak_sweep_run
import ik_clients
import ti_apply
import ti_config
import ti_proposal
import tis_ledger
import ts_rules
import ts_sweep_ledger
import ts_sweep_links
from ak_album import AcquireLock
from ak_errors import AlbumKitError
from ak_progress import SweepTimer
from ak_sweep_run import StopReason
from ti_config import IdentifySettings
from ts_errors import ConfigError, TagsmithError
from ts_records import OutcomeStatus
from ts_rules import Rules
from ts_sweep_ledger import VisitRecord, VisitStatus

#: Exceptions isolated to one album while reading proposals or applying offline.
_ALBUM_ERRORS = (TagsmithError, AlbumKitError, OSError)
#: Visit statuses counted as errors when computing the CLI exit code.
_ERROR_STATUSES: frozenset[VisitStatus] = frozenset(
    {VisitStatus.TRACK_ERRORS, VisitStatus.FAILED}
)


def _offline_fetch(_url: str, _timeout: float, _headers: Mapping[str, str]) -> bytes:
    """Hard guard ensuring `--mode apply` never performs network I/O."""
    raise ik_clients.IdentifyClientError(
        "offline apply sweep: network access is disabled"
    )


@dataclass(frozen=True)
class ApplySweepOptions:
    """Validated options controlling one offline identify `--mode apply` sweep."""

    library: Path
    rules_path: Path | None = None
    auto_apply: bool = False
    dry_run: bool = False
    limit: int | None = None
    pause_seconds: float = 0.0
    stop_after: int | None = None
    restart: bool = False
    changed_list: Path | None = None


@dataclass(frozen=True)
class ApplySweepWiring:
    """Injectable external seams for `run_apply_sweep`."""

    acquire_lock: AcquireLock
    now: Callable[[], datetime]
    environ: Mapping[str, str]
    version: str
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True)
class ApplySweepReport:
    """Complete result of one offline identify apply sweep."""

    library: Path
    dry_run: bool
    rules_digest: str
    ledger: Path
    albums_total: int
    skipped_done: int
    skipped_no_proposal: int
    skipped_ambiguous: int
    skipped_linked: int
    visited: tuple[VisitRecord, ...]
    errors: tuple[str, ...]
    remaining: int
    stop: StopReason
    ledger_problems: tuple[str, ...]
    changed_list_error: str | None = None

    @property
    def has_errors(self) -> bool:
        """True when any visited album failed/errored or `--stop-after` halted the run."""
        return (
            self.stop is StopReason.REFUSALS
            or bool(self.errors)
            or any(visit.status in _ERROR_STATUSES for visit in self.visited)
        )


@dataclass
class _Tally:
    """Mutable counters accumulated across albums in one apply sweep."""

    skipped_no_proposal: int = 0
    skipped_ambiguous: int = 0
    skipped_linked: int = 0
    streak: int = 0
    visited: list[VisitRecord] = dataclasses.field(default_factory=list)
    errors: list[str] = dataclasses.field(default_factory=list)
    changed_paths: dict[str, None] = dataclasses.field(default_factory=dict)
    changed_list_error: str | None = None


@dataclass(frozen=True)
class _Context:
    """Shared inputs across album visits in one apply sweep."""

    options: ApplySweepOptions
    wiring: ApplySweepWiring
    rules: Rules
    settings: IdentifySettings
    rules_digest: str
    ledger: Path
    target_list: Path | None
    apply_wiring: ti_apply.ApplyWiring
    progress: Callable[[str], None]


def _utc_iso(now: datetime) -> str:
    """Format *now* as an ISO-8601 UTC timestamp ending with ``Z``."""
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _auto_pick_index(
    proposal: ti_proposal.IdentifyProposal, auto_pick_mbid: str
) -> int | None:
    """Return index of *auto_pick_mbid* inside `proposal.candidates`, or `None`."""
    wanted = auto_pick_mbid.strip().lower()
    for index, candidate in enumerate(proposal.candidates):
        if candidate.mbid.strip().lower() == wanted:
            return index
    return None


def _save_changed(ctx: _Context, tally: _Tally) -> bool:
    """Atomically write `--changed-list`; return True if Ctrl-C arrived during write."""
    if ctx.target_list is None:
        return False
    err, late = ak_changed.write_changed_list(
        ctx.target_list, lambda: tuple(tally.changed_paths), ctx.progress
    )
    tally.changed_list_error = err
    return late


def _apply_one(
    album: Path,
    name: str,
    candidate_index: int,
    expected_mbid: str,
    ctx: _Context,
    tally: _Tally,
) -> VisitRecord:
    """Apply one clear-winner proposal offline and return its `VisitRecord`."""
    now_iso = _utc_iso(ctx.wiring.now())
    try:
        report = ti_apply.apply_release(
            album,
            rules=ctx.rules,
            settings=ctx.settings,
            wiring=ctx.apply_wiring,
            dry_run=ctx.options.dry_run,
            candidate_index=candidate_index,
            expected_mbid=expected_mbid,
        )
    except _ALBUM_ERRORS as error:
        tally.errors.append(f"{name}: {error}")
        return VisitRecord(
            album=name,
            status=VisitStatus.FAILED,
            rules_digest=ctx.rules_digest,
            errors=1,
            recorded_at=now_iso,
        )
    if report.refusal is not None:
        tally.errors.append(f"{name}: {report.refusal}")
        return VisitRecord(
            album=name,
            status=VisitStatus.FAILED,
            rules_digest=ctx.rules_digest,
            run_id=report.run_id,
            errors=1,
            exit_code=2,
            recorded_at=now_iso,
        )
    changed = sum(1 for _, o in report.outcomes if o.status is OutcomeStatus.CHANGED)
    unchanged = sum(
        1 for _, o in report.outcomes if o.status is OutcomeStatus.UNCHANGED
    )
    errors = sum(1 for _, o in report.outcomes if o.status is OutcomeStatus.ERROR)
    if report.record_error is not None:
        tally.errors.append(f"{name}: {report.record_error}")
    save_interrupted = False
    if changed and not ctx.options.dry_run:
        tally.changed_paths.update(dict.fromkeys(report.changed_paths(report.album)))
        save_interrupted = _save_changed(ctx, tally)
    if report.interrupted or save_interrupted:
        status = VisitStatus.INTERRUPTED
    elif report.record_error is not None:
        status = VisitStatus.FAILED
    elif errors:
        status = VisitStatus.TRACK_ERRORS
    else:
        status = VisitStatus.OK
    exit_code = (
        1
        if status is VisitStatus.TRACK_ERRORS
        else (0 if status is VisitStatus.OK else 2)
    )
    return VisitRecord(
        album=name,
        status=status,
        rules_digest=ctx.rules_digest,
        run_id=report.run_id,
        changed=changed,
        unchanged=unchanged,
        errors=errors,
        exit_code=exit_code,
        recorded_at=now_iso,
    )


def _visit_candidate(
    album: Path, name: str, progress_line: str, ctx: _Context, tally: _Tally
) -> StopReason | None:
    """Inspect *album*'s proposal, apply if auto-picked, and record in ledger."""
    try:
        proposal = ti_proposal.load_proposal(album)
    except _ALBUM_ERRORS as error:
        ctx.progress(progress_line)
        tally.errors.append(f"{name}: {error}")
        record = VisitRecord(
            album=name,
            status=VisitStatus.FAILED,
            rules_digest=ctx.rules_digest,
            errors=1,
            recorded_at=_utc_iso(ctx.wiring.now()),
        )
    else:
        if proposal is None:
            tally.skipped_no_proposal += 1
            return None
        if proposal.auto_pick_mbid is None:
            tally.skipped_ambiguous += 1
            return None
        if tally.visited and ctx.options.pause_seconds:
            ctx.wiring.sleep(ctx.options.pause_seconds)
        index = _auto_pick_index(proposal, proposal.auto_pick_mbid)
        ctx.progress(progress_line)
        if index is None:
            tally.errors.append(
                f"{name}: auto_pick_mbid {proposal.auto_pick_mbid} not in candidates"
            )
            record = VisitRecord(
                album=name,
                status=VisitStatus.FAILED,
                rules_digest=ctx.rules_digest,
                errors=1,
                recorded_at=_utc_iso(ctx.wiring.now()),
            )
        else:
            record = _apply_one(album, name, index, proposal.auto_pick_mbid, ctx, tally)

    tally.visited.append(record)
    tally.streak = tally.streak + 1 if record.status is VisitStatus.FAILED else 0
    if not ctx.options.dry_run:
        try:
            _, late = ak_sweep_base.finished_despite_ctrl_c(
                lambda: ts_sweep_ledger.append_record(ctx.ledger, record)
            )
        except ak_sweep_run.LEDGER_ERRORS as error:
            ctx.progress(f"the ledger cannot be read or written: {error}")
            return StopReason.LEDGER
        if late:
            return StopReason.INTERRUPTED
    if record.status is VisitStatus.INTERRUPTED:
        return StopReason.INTERRUPTED
    if ctx.options.stop_after is not None and tally.streak >= ctx.options.stop_after:
        return StopReason.REFUSALS
    return None


def _visit_all(
    pending: list[Path], ctx: _Context, tally: _Tally
) -> tuple[StopReason, int]:
    """Iterate *pending* albums offline, applying only clear-winner proposals."""
    options = ctx.options
    timer = SweepTimer(ctx.wiring.clock)
    for index, album in enumerate(pending):
        left = len(pending) - index
        if options.limit is not None and len(tally.visited) >= options.limit:
            return StopReason.LIMIT, left
        name = album.relative_to(options.library).as_posix()
        if ak_sweep_run.linked_now(album, options.library):
            ctx.progress(f"skipped album {name}: reached through a link; not run")
            tally.skipped_linked += 1
            continue
        if not os.path.lexists(ti_proposal.proposal_dir(album)):
            tally.skipped_no_proposal += 1
            continue
        before = len(tally.visited)
        line = f"[{index + 1}/{len(pending)}] {name}{timer.suffix(left)}"
        try:
            stop = _visit_candidate(album, name, line, ctx, tally)
        except KeyboardInterrupt:
            return StopReason.INTERRUPTED, left
        if len(tally.visited) > before:
            timer.count_visit()
        if stop is not None:
            return stop, left - (len(tally.visited) - before)
    return StopReason.FINISHED, 0


def run_apply_sweep(
    options: ApplySweepOptions,
    wiring: ApplySweepWiring,
    progress: Callable[[str], None],
) -> ApplySweepReport:
    """Run an offline, resumable apply sweep over existing clear-winner proposals."""
    rules = ts_rules.load_rules(options.rules_path, wiring.environ)
    settings = ti_config.load_identify_settings(options.rules_path, wiring.environ)
    if not settings.auto_apply and not options.auto_apply:
        raise ConfigError(
            "--mode apply requires [identify].auto_apply = true in rules.toml "
            "or --auto-apply"
        )
    rules_digest = settings.digest()
    ledger = tis_ledger.ledger_path(options.library, wiring.environ)
    target_list = None if options.dry_run else options.changed_list
    apply_wiring = ti_apply.ApplyWiring(
        acquire_lock=wiring.acquire_lock,
        now=wiring.now,
        fetch_fn=_offline_fetch,
        sleep_fn=wiring.sleep,
        user_agent=ti_config.user_agent(wiring.version, None),
    )

    def _on_skip(artist: str) -> None:
        progress(f"skipped artist {artist}: cannot list folder")

    with ak_sweep_base.held(ak_sweep_base.lock_path(ledger)):
        if options.restart:
            if not options.dry_run:
                ts_sweep_ledger.clear_ledger(ledger)
            records: tuple[VisitRecord, ...] = ()
            problems: tuple[str, ...] = ()
        else:
            records, problems = ts_sweep_ledger.read_ledger(ledger)
        for problem in problems:
            progress(f"ledger warning ({ledger.name}): {problem}")
        done = ts_sweep_ledger.completed_albums(records, rules_digest)
        albums = ts_sweep_links.albums_and_links(options.library, on_skip=_on_skip)
        pending = [
            a for a in albums if a.relative_to(options.library).as_posix() not in done
        ]
        tally = _Tally()
        if target_list is not None:
            earlier = () if options.restart else ak_changed.existing_paths(target_list)
            tally.changed_paths.update(dict.fromkeys(earlier))
        ctx = _Context(
            options=options,
            wiring=wiring,
            rules=rules,
            settings=settings,
            rules_digest=rules_digest,
            ledger=ledger,
            target_list=target_list,
            apply_wiring=apply_wiring,
            progress=progress,
        )
        if _save_changed(ctx, tally):
            stop, remaining = StopReason.INTERRUPTED, len(pending)
        else:
            stop, remaining = _visit_all(pending, ctx, tally)

    return ApplySweepReport(
        library=options.library,
        dry_run=options.dry_run,
        rules_digest=rules_digest,
        ledger=ledger,
        albums_total=len(albums),
        skipped_done=len(albums) - len(pending),
        skipped_no_proposal=tally.skipped_no_proposal,
        skipped_ambiguous=tally.skipped_ambiguous,
        skipped_linked=tally.skipped_linked,
        visited=tuple(tally.visited),
        errors=tuple(tally.errors),
        remaining=remaining,
        stop=stop,
        ledger_problems=problems,
        changed_list_error=tally.changed_list_error,
    )
