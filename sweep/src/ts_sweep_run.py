"""Library apply sweep over `ak_sweep_run.visit_all`, `ak_sweep_base.held`, and `ak_changed`.

Holds the per-library sweep lock, reads and appends the resumable JSONL ledger with
`rules_digest`, pre-scans candidate albums in-process to skip clean albums without
spawning a child or creating `.tagsmith/`, drives `ak_sweep_run.visit_all` for dirty
albums, merges per-child `--changed-list` outputs via `ak_changed.changed_union`, and
formats text and JSON reports.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Protocol

import ts_sweep_located  # noqa: F401 - puts album and shared libraries on sys.path
import ak_changed
import ak_exit
import ak_run_folders
import ak_summary
import ak_sweep_base
import ak_sweep_run
import library_walk
import ts_manifest
import ts_rules
import ts_sweep_child
import ts_sweep_ledger
import ts_sweep_links
import ts_sweep_scan
from ak_errors import AlbumKitError
from ak_layout import ToolLayout
from ak_sweep_child import ChildRunner
from ak_sweep_run import MadeRun, StopReason, VisitPlan
from ts_layout import TAGSMITH_LAYOUT
from ts_records import OutcomeStatus
from ts_sweep_ledger import VisitRecord, VisitStatus

#: Indentation for structured `--json` sweep apply output.
_JSON_INDENT: Final = 2
#: Visit statuses that count toward `--stop-after` consecutive failure streaks.
_STREAK_STATUSES: Final[frozenset[VisitStatus]] = frozenset(
    {VisitStatus.FAILED, VisitStatus.TIMED_OUT}
)
#: Visit statuses that represent an album-level error for exit code reporting.
_ERROR_STATUSES: Final[frozenset[VisitStatus]] = frozenset(
    {VisitStatus.TRACK_ERRORS, VisitStatus.FAILED, VisitStatus.TIMED_OUT}
)


class RulesLike(Protocol):
    """What the sweep reads from a half's rules: the digest that keys its ledger."""

    @property
    def digest(self) -> str:
        """A hash of the rule settings; a changed rules file voids the ledger."""


@dataclass(frozen=True)
class SweepKind:
    """What differs between the tag half's apply sweep and another half's.

    The art half's sweep supplies its own: the same loop, ledger codec, and manifest
    tally, with its own layout, rules, clean-album test, child command line, and ledger.
    """

    layout: ToolLayout
    load_rules: Callable[[Path | None, Mapping[str, str]], RulesLike]
    needs_change: Callable[[Path, RulesLike], bool]
    build_argv: Callable[..., list[str]]
    ledger_path: Callable[[Path, Mapping[str, str]], Path]
    #: Why a no-change album is held back unrecorded (so a later run retries it), if so.
    held_back: Callable[[Path, RulesLike], str | None] = lambda _album, _rules: None


def _tag_needs_change(album: Path, rules: RulesLike) -> bool:
    """`album_needs_change` for the loop's `RulesLike`, always `Rules` for this kind."""
    assert isinstance(rules, ts_rules.Rules)  # `ts_rules.load_rules` is its loader
    return ts_sweep_scan.album_needs_change(album, rules)


#: The tag half's sweep: `album.py --mode apply` per dirty album.
TAG_KIND: Final = SweepKind(
    layout=TAGSMITH_LAYOUT,
    load_rules=ts_rules.load_rules,
    needs_change=_tag_needs_change,
    build_argv=ts_sweep_child.build_album_argv,
    ledger_path=ts_sweep_ledger.ledger_path,
)


class _CleanLedgerError(Exception):
    """Internal signal that recording a clean album to the ledger failed."""


@dataclass(frozen=True)
class ApplySweepOptions:
    """Validated options controlling one library `--mode apply` sweep."""

    library: Path
    rules_path: Path | None = None
    dry_run: bool = False
    limit: int | None = None
    pause_s: float = 0.0
    stop_after: int | None = None
    restart: bool = False
    changed_list: Path | None = None
    timeout_s: float = ts_sweep_child.DEFAULT_CHILD_TIMEOUT_S


@dataclass(frozen=True)
class SweepWiring:
    """Injectable external seams for `run_apply_sweep`."""

    run_child: ChildRunner
    sleep: Callable[[float], None]
    now: Callable[[], datetime]
    environ: Mapping[str, str]
    python: str = sys.executable


@dataclass(frozen=True)
class _RunTally:
    """Per-track counts read back from one child album's manifest."""

    changed: int
    unchanged: int
    errors: int


@dataclass(frozen=True)
class ApplySweepReport:
    """Complete result of one library `--mode apply` sweep."""

    library: Path
    dry_run: bool
    rules_digest: str
    ledger: Path
    albums_total: int
    skipped_done: int
    skipped_clean: int
    skipped_linked: int
    visited: tuple[VisitRecord, ...]
    dropped: tuple[str, ...]
    remaining: int
    stop: StopReason
    ledger_problems: tuple[str, ...]
    changed_list_error: str | None = None
    skipped_held: int = 0

    @property
    def has_errors(self) -> bool:
        """Return True when any visited album errored or `--stop-after` halted the run."""
        return self.stop is StopReason.REFUSALS or any(
            visit.status in _ERROR_STATUSES for visit in self.visited
        )


def real_wiring() -> SweepWiring:
    """Return production `SweepWiring` bound to `run_album_child`, `time.sleep`, and UTC."""
    return SweepWiring(
        run_child=ts_sweep_child.run_album_child,
        sleep=time.sleep,
        now=lambda: datetime.now(UTC),
        environ=os.environ,
        python=sys.executable,
    )


def _utc_iso(now: Callable[[], datetime]) -> str:
    """Return an ISO-8601 UTC timestamp string ending with ``Z``."""
    return now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_manifest_tally(
    album: Path,
    run_id: str,
    progress: Callable[[str], None],
    layout: ToolLayout = TAGSMITH_LAYOUT,
) -> _RunTally | None:
    """Read *run_id*'s manifest under *album* and tally track outcomes."""
    try:
        run_dir = ak_run_folders.run_folder(album, run_id, layout)
        manifest = ts_manifest.read_manifest(run_dir)
    except (AlbumKitError, OSError) as error:
        progress(f"{album.name}: could not read run {run_id} manifest: {error}")
        return None
    changed = 0
    unchanged = 0
    errors = 0
    for track in manifest.tracks:
        if track.after is None:
            continue
        if track.after.status is OutcomeStatus.CHANGED:
            changed += 1
        elif track.after.status is OutcomeStatus.UNCHANGED:
            unchanged += 1
        else:
            errors += 1
    return _RunTally(changed=changed, unchanged=unchanged, errors=errors)


def _visit_status(made: MadeRun[_RunTally]) -> VisitStatus:
    """Map a finished child `MadeRun` to its `VisitStatus`."""
    result = made.result
    if result.timed_out:
        return VisitStatus.TIMED_OUT
    if result.interrupted or result.exit_code == ak_exit.EXIT_INTERRUPTED:
        return VisitStatus.INTERRUPTED
    if result.exit_code == ak_exit.EXIT_OK:
        return VisitStatus.OK
    if result.exit_code == ak_exit.EXIT_TRACK_ERRORS:
        return VisitStatus.TRACK_ERRORS
    return VisitStatus.FAILED


def run_apply_sweep(
    options: ApplySweepOptions,
    wiring: SweepWiring,
    progress: Callable[[str], None],
    kind: SweepKind = TAG_KIND,
) -> ApplySweepReport:
    """Run one paced, resumable `--mode apply` sweep across `options.library`."""
    rules = kind.load_rules(options.rules_path, wiring.environ)
    ledger = kind.ledger_path(options.library, wiring.environ)
    lock = ak_sweep_base.lock_path(ledger)

    with ak_sweep_base.held(lock):
        if options.restart:
            if not options.dry_run:
                ts_sweep_ledger.clear_ledger(ledger)
            records: tuple[VisitRecord, ...] = ()
            ledger_problems: tuple[str, ...] = ()
        else:
            records, ledger_problems = ts_sweep_ledger.read_ledger(ledger)
        for problem in ledger_problems:
            progress(f"ledger warning ({ledger.name}): {problem}")

        done = ts_sweep_ledger.completed_albums(records, rules.digest)

        def _on_skip(artist: str) -> None:
            progress(f"skipped artist {artist}: cannot list folder")

        all_albums = library_walk.album_dirs(options.library, on_skip=_on_skip)
        linked = ts_sweep_links.linked_albums(options.library, _on_skip)
        linked_set = frozenset(linked)
        all_albums = [
            album
            for album in all_albums
            if album.relative_to(options.library).as_posix() not in linked_set
        ]
        pending: list[Path] = []
        skipped_done = 0
        skipped_linked = len(linked)
        for name in linked:
            progress(
                f"skipped album {name}: reached through a link or outside "
                "the library; not run"
            )
        for album in all_albums:
            name = album.relative_to(options.library).as_posix()
            if name in done:
                skipped_done += 1
                continue
            pending.append(album)

        skipped_clean = 0
        skipped_held = 0
        child_env = dict(wiring.environ)

        def _should_pass_over(album: Path, name: str, _label: str) -> bool:
            nonlocal skipped_clean, skipped_held
            if kind.needs_change(album, rules):
                return False
            reason = kind.held_back(album, rules)
            if reason is not None:
                # Left unrecorded: a later sweep judges the album again.
                skipped_held += 1
                progress(f"{name}: not recorded clean: {reason}")
                return True
            if not options.dry_run:
                clean_rec = VisitRecord(
                    album=name,
                    status=VisitStatus.CLEAN,
                    rules_digest=rules.digest,
                    recorded_at=_utc_iso(wiring.now),
                )
                try:
                    ts_sweep_ledger.append_record(ledger, clean_rec)
                except ak_sweep_run.LEDGER_ERRORS as error:
                    progress(f"the ledger cannot be read or written: {error}")
                    raise _CleanLedgerError from error
            skipped_clean += 1
            return True

        def _plan_visit(
            album: Path, _name: str, child_lists: tuple[Path, ...]
        ) -> VisitPlan:
            child_list = child_lists[0] if child_lists else None
            argv = kind.build_argv(
                album,
                rules=options.rules_path,
                dry_run=options.dry_run,
                changed_list=child_list,
                python=wiring.python,
            )
            return VisitPlan(argv=argv, timeout_s=options.timeout_s, env=child_env)

        def _build_visit(
            album: Path, name: str, made: MadeRun[_RunTally]
        ) -> VisitRecord:
            tally = made.tally
            status = _visit_status(made)
            if status is VisitStatus.OK:
                reason = kind.held_back(album, rules)
                if reason is not None:
                    # Recorded outside the done statuses: a later sweep plans it again.
                    status = VisitStatus.HELD
                    progress(f"{name}: not recorded done: {reason}")
            return VisitRecord(
                album=name,
                status=status,
                rules_digest=rules.digest,
                run_id=made.run_id,
                changed=tally.changed if tally is not None else 0,
                unchanged=tally.unchanged if tally is not None else 0,
                errors=tally.errors if tally is not None else 0,
                exit_code=made.result.exit_code,
                recorded_at=_utc_iso(wiring.now),
            )

        def _build_error_visit(_album: Path, name: str, _error: OSError) -> VisitRecord:
            return VisitRecord(
                album=name,
                status=VisitStatus.FAILED,
                rules_digest=rules.digest,
                recorded_at=_utc_iso(wiring.now),
            )

        def _next_streak(streak: int, visit: VisitRecord) -> int:
            return streak + 1 if visit.status in _STREAK_STATUSES else 0

        target_list = None if options.dry_run else options.changed_list
        with ak_changed.changed_union(
            target_list,
            progress,
            layout=kind.layout,
            restart=options.restart,
        ) as union:
            unions = (union,) if union is not None else ()
            record_fn: Callable[[VisitRecord], None] | None = (
                None
                if options.dry_run
                else lambda visit: ts_sweep_ledger.append_record(ledger, visit)
            )
            visited_so_far: list[VisitRecord] = []
            try:
                loop = ak_sweep_run.visit_all(
                    options.library,
                    pending,
                    layout=kind.layout,
                    run_child=wiring.run_child,
                    sleep=wiring.sleep,
                    progress=progress,
                    plan_visit=_plan_visit,
                    read_tally=lambda album, run_id: _read_manifest_tally(
                        album, run_id, progress, kind.layout
                    ),
                    build_visit=_build_visit,
                    build_error_visit=_build_error_visit,
                    limit=options.limit,
                    pause_s=options.pause_s,
                    stop_after=options.stop_after,
                    unions=unions,
                    record_visit=record_fn,
                    is_interrupted=lambda visit: (
                        visit.status is VisitStatus.INTERRUPTED
                    ),
                    next_streak=_next_streak,
                    should_pass_over=_should_pass_over,
                    on_visit_recorded=lambda items: visited_so_far.append(items[-1]),
                )
            except _CleanLedgerError:
                loop = ak_sweep_run.SweepLoopResult(
                    visited=tuple(visited_so_far),
                    dropped=(),
                    remaining=max(
                        0,
                        len(pending)
                        - len(visited_so_far)
                        - skipped_clean
                        - skipped_held,
                    ),
                    stop=StopReason.LEDGER,
                )
        list_errs = ak_changed.list_errors(union)
        changed_list_error = "; ".join(list_errs) if list_errs else None

    return ApplySweepReport(
        library=options.library,
        dry_run=options.dry_run,
        rules_digest=rules.digest,
        ledger=ledger,
        albums_total=len(all_albums) + skipped_linked,
        skipped_done=skipped_done,
        skipped_clean=skipped_clean,
        skipped_linked=skipped_linked,
        visited=loop.visited,
        dropped=loop.dropped,
        remaining=loop.remaining,
        stop=loop.stop,
        ledger_problems=ledger_problems,
        changed_list_error=changed_list_error,
        skipped_held=skipped_held,
    )


def format_apply_sweep_text(report: ApplySweepReport, *, prog: str) -> str:
    """Format *report* as a human-readable sweep summary table and closing counts."""
    label = "apply (dry run)" if report.dry_run else "apply"
    album_word = "album" if len(report.visited) == 1 else "albums"
    lines = ak_summary.header_lines(
        prog, label, f"{len(report.visited)} {album_word} visited", report.library
    )
    if report.visited:
        rows = [
            [
                visit.album,
                visit.status.value,
                str(visit.changed),
                str(visit.errors),
                visit.run_id or ak_summary.EMPTY,
            ]
            for visit in report.visited
        ]
        lines.extend(
            ak_summary.table(
                ["#", "album", "status", "changed", "errors", "run"],
                rows,
                [""] * len(rows),
            )
        )
        lines.append("")
    held = [("held back", report.skipped_held)] if report.skipped_held else []
    lines.append(
        ak_summary.counts_line(
            ("visited", len(report.visited)),
            ("skipped clean", report.skipped_clean),
            *held,
            ("skipped done", report.skipped_done),
            ("skipped linked", report.skipped_linked + len(report.dropped)),
            ("remaining", report.remaining),
            ("stop", report.stop.value),
        )
    )
    return ak_summary.report_text(lines)


def format_apply_sweep_json(report: ApplySweepReport) -> str:
    """Format *report* as an indented UTF-8 JSON object."""
    payload = {
        "mode": "apply",
        "dry_run": report.dry_run,
        "library": str(report.library),
        "rules_digest": report.rules_digest,
        "ledger": str(report.ledger),
        "albums_total": report.albums_total,
        "skipped_done": report.skipped_done,
        "skipped_clean": report.skipped_clean,
        "skipped_linked": report.skipped_linked,
        "dropped": list(report.dropped),
        "remaining": report.remaining,
        "stop": report.stop.value,
        "ledger_problems": list(report.ledger_problems),
        "changed_list_error": report.changed_list_error,
        **({"skipped_held": report.skipped_held} if report.skipped_held else {}),
        "visited": [
            {
                "album": v.album,
                "status": v.status.value,
                "rules_digest": v.rules_digest,
                "run_id": v.run_id,
                "changed": v.changed,
                "unchanged": v.unchanged,
                "errors": v.errors,
                "exit_code": v.exit_code,
                "recorded_at": v.recorded_at,
            }
            for v in report.visited
        ],
    }
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"
