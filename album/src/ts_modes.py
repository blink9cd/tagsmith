"""CLI option validation, dependency wiring, and mode dispatch for `tagsmith album`.

Dispatches ``scan``, ``apply``, ``undo``, ``prune``, and ``accept`` using injected
`Wiring` (lock acquisition, clock, environment) so tests run deterministically without
touching real user state directories.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_album
import ak_changed
import ak_exit
import ak_recorder
import ak_run_folders
import run_lock
import ts_accept
import ts_layout
import ts_manifest
import ts_peer_runs
import ts_prune
import ts_report
import ts_rules
import ts_run
import ts_undo
import ts_undo_state
from ak_album import AcquireLock
from ts_layout import TAGSMITH_LAYOUT
from ts_rules import Rules

#: Mode names accepted by ``--mode``.
MODE_SCAN: Final = "scan"
MODE_APPLY: Final = "apply"
MODE_UNDO: Final = "undo"
MODE_PRUNE: Final = "prune"
MODE_ACCEPT: Final = "accept"
ALL_MODES: Final = (MODE_SCAN, MODE_APPLY, MODE_UNDO, MODE_PRUNE, MODE_ACCEPT)

#: Which modes accept each optional flag.
_DRY_RUN_MODES: Final = frozenset({MODE_APPLY, MODE_PRUNE, MODE_ACCEPT})
_RULES_MODES: Final = frozenset({MODE_SCAN, MODE_APPLY})
_TRACK_MODES: Final = frozenset({MODE_SCAN, MODE_APPLY, MODE_UNDO})
_CHANGED_LIST_MODES: Final = frozenset({MODE_APPLY, MODE_UNDO})
_PENDING_MODES: Final = frozenset({MODE_UNDO})
_PROGRESS_MODES: Final = frozenset({MODE_APPLY, MODE_UNDO})


@dataclass(frozen=True)
class Wiring:
    """External seams injected into mode handlers for testing."""

    acquire_lock: AcquireLock
    now: Callable[[], datetime]
    environ: Mapping[str, str]


def real_wiring() -> Wiring:
    """Return production `Wiring` bound to `run_lock`, UTC clock, and `os.environ`."""
    return Wiring(
        acquire_lock=run_lock.acquire,
        now=lambda: datetime.now(UTC),
        environ=os.environ,
    )


def load_rules_for_cli(path: Path | None, environ: Mapping[str, str]) -> Rules:
    """Load `Rules` from explicit *path* or the default XDG config location."""
    return ts_rules.load_rules(path, environ)


def refuse_misplaced(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Call `parser.error` if any option is incompatible with `args.mode`."""
    mode: str = args.mode
    if args.run_id is not None and mode != MODE_UNDO:
        parser.error(f"--run-id is only valid with --mode {MODE_UNDO}")
    if args.dry_run and mode not in _DRY_RUN_MODES:
        parser.error("--dry-run is only valid with --mode apply, prune, or accept")
    if args.rules is not None and mode not in _RULES_MODES:
        parser.error("--rules is only valid with --mode scan or apply")
    if args.track is not None and mode not in _TRACK_MODES:
        parser.error("--track is only valid with --mode scan, apply, or undo")
    if args.changed_list is not None:
        if mode not in _CHANGED_LIST_MODES:
            parser.error("--changed-list is only valid with --mode apply or undo")
        if args.dry_run:
            parser.error("--changed-list cannot be used with --dry-run")
    _refuse_misplaced_undo_flags(parser, args)


def _refuse_misplaced_undo_flags(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    """Call `parser.error` if `--pending` or `--progress-lines` is misplaced."""
    if args.pending:
        if args.mode not in _PENDING_MODES:
            parser.error(f"--pending is only valid with --mode {MODE_UNDO}")
        if args.run_id is not None:
            parser.error("--pending cannot be given with --run-id")
    if args.progress_lines:
        if args.mode not in _PROGRESS_MODES:
            parser.error("--progress-lines is only valid with --mode apply or undo")
        if args.json:
            parser.error("--progress-lines cannot be given with --json")


def _run_scan(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    _notice: Callable[[str], None],
    write_stdout: Callable[[str], None],
) -> int:
    """Execute ``--mode scan`` (read-only) and emit text or JSON output."""
    rules = load_rules_for_cli(args.rules, wiring.environ)
    report = ts_run.scan_album(args.album, rules, track=args.track)
    with ak_exit.report_writes():
        text = (
            ts_report.format_scan_json(report)
            if args.json
            else ts_report.format_scan_text(report, prog=prog)
        )
        write_stdout(text)
    return ak_exit.EXIT_OK


def _run_apply(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    notice: Callable[[str], None],
    write_stdout: Callable[[str], None],
) -> int:
    """Execute ``--mode apply`` (or ``--dry-run``), emit report, and write changed list.

    The record line and each track's count always stream to stdout (not on a dry run
    or with ``--json``). With ``--progress-lines``, the counts line also ends with the
    undo state after the run, measured before the report is written.
    """
    rules = load_rules_for_cli(args.rules, wiring.environ)
    progress_out = (
        None
        if (args.dry_run or args.json)
        else (lambda line: write_stdout(f"{line}\n"))
    )
    report = ts_run.apply_album(
        args.album,
        rules,
        dry_run=bool(args.dry_run),
        acquire_lock=wiring.acquire_lock,
        started=wiring.now(),
        track=args.track,
        progress=notice,
        progress_out=progress_out,
    )
    # Read after the lock is released: harmless, since every undo re-runs the peer
    # check under the lock, and the counts are advisory.
    suffix = (
        ts_undo_state.undo_state_suffix(report.album, prog=prog, notice=notice)
        if args.progress_lines
        else ()
    )
    with ak_exit.report_writes():
        written = ak_changed.write_changed_list(
            args.changed_list,
            lambda: report.changed_paths(report.album),
            notice,
        )
        text = (
            ts_report.format_apply_json(report)
            if args.json
            else ts_report.format_apply_text(report, prog=prog, counts_suffix=suffix)
        )
        write_stdout(text)
        return ak_exit.report_exit(report, prog, written, notice)


def _run_undo(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    notice: Callable[[str], None],
    write_stdout: Callable[[str], None],
) -> int:
    """Execute ``--mode undo``, restore raw tags, emit report, and write changed list.

    With ``--progress-lines``, the run's record line goes to stdout before the undo
    starts, once its manifest is read, and the counts line ends with the undo state
    measured after it, inside the lock and before the report is written.
    """
    album = ak_album.resolve_album(args.album)
    track = None if args.track is None else ak_album.album_relative(album, args.track)
    with ak_album.album_lock(album, TAGSMITH_LAYOUT, acquire=wiring.acquire_lock):
        run_dir = ts_undo_state.select_undo_run(
            album, args.run_id, TAGSMITH_LAYOUT, pending=bool(args.pending)
        )
        ts_peer_runs.refuse_if_peer_newer(
            album,
            run_dir.name,
            ts_layout.ART_PEER_LAYOUT,
            ts_layout.IDENTIFY_PEER_LAYOUT,
            include_genres=True,
        )
        newest = not ak_run_folders.newer_runs(album, run_dir.name, TAGSMITH_LAYOUT)
        manifest = ts_manifest.read_manifest(run_dir)
        if args.progress_lines:
            write_stdout(f"{ak_recorder.record_line(TAGSMITH_LAYOUT, run_dir.name)}\n")
        report = ts_undo.undo_run(album, run_dir, manifest, newest=newest, track=track)
        suffix = (
            ts_undo_state.undo_state_suffix(album, prog=prog, notice=notice)
            if args.progress_lines
            else ()
        )
    with ak_exit.report_writes():
        written = ak_changed.write_changed_list(
            args.changed_list,
            lambda: report.changed_paths(album),
            notice,
        )
        text = (
            ts_report.format_undo_json(report, album=album)
            if args.json
            else ts_report.format_undo_text(
                report, album=album, prog=prog, counts_suffix=suffix
            )
        )
        write_stdout(text)
        return ak_exit.report_exit(report, prog, written, notice)


def _run_prune(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    _notice: Callable[[str], None],
    write_stdout: Callable[[str], None],
) -> int:
    """Execute ``--mode prune`` (or ``--dry-run``) and emit text or JSON output."""
    album = ak_album.resolve_album(args.album)
    report = ts_prune.prune_album(
        album, dry_run=bool(args.dry_run), acquire_lock=wiring.acquire_lock
    )
    with ak_exit.report_writes():
        text = (
            ts_report.format_prune_json(report, album=album)
            if args.json
            else ts_report.format_prune_text(report, album=album, prog=prog)
        )
        write_stdout(text)
    return ak_exit.EXIT_TRACK_ERRORS if report.errors else ak_exit.EXIT_OK


def _run_accept(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    _notice: Callable[[str], None],
    write_stdout: Callable[[str], None],
) -> int:
    """Execute ``--mode accept`` (or ``--dry-run``) and emit text or JSON output."""
    album = ak_album.resolve_album(args.album)
    report = ts_accept.accept_album(
        album,
        dry_run=bool(args.dry_run),
        acquire_lock=wiring.acquire_lock,
        environ=wiring.environ,
        now=wiring.now(),
    )
    with ak_exit.report_writes():
        text = (
            ts_report.format_accept_json(report, album=album)
            if args.json
            else ts_report.format_accept_text(report, album=album, prog=prog)
        )
        write_stdout(text)
    if report.refused:
        return ak_exit.EXIT_CANNOT_RUN
    return ak_exit.EXIT_TRACK_ERRORS if report.error else ak_exit.EXIT_OK


_HANDLERS: Final[
    dict[
        str,
        Callable[
            [
                argparse.Namespace,
                Wiring,
                str,
                Callable[[str], None],
                Callable[[str], None],
            ],
            int,
        ],
    ]
] = {
    MODE_SCAN: _run_scan,
    MODE_APPLY: _run_apply,
    MODE_UNDO: _run_undo,
    MODE_PRUNE: _run_prune,
    MODE_ACCEPT: _run_accept,
}


def dispatch(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    notice: Callable[[str], None],
    write_stdout: Callable[[str], None],
) -> int:
    """Run the handler selected by `args.mode` and return its process exit code."""
    return _HANDLERS[args.mode](args, wiring, prog, notice, write_stdout)
