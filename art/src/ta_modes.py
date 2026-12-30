"""Option validation, dependency wiring, and mode dispatch for `tagsmith art`.

Dispatches ``scan``, ``find``, ``apply``, ``undo``, ``prune``, and ``accept`` through an
injected `Wiring` (lock, clock, environment, network, `jpegtran`, version), so tests run
deterministically with no real network, tool, or user state. Only `find` uses `fetch`.
"""

from __future__ import annotations

import argparse
import os
import shutil
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_album
import ak_changed
import ak_exit
import ak_recorder
import run_lock
import ta_apply
import ta_find
import ta_http
import ta_plan
import ta_read
import ta_report
import ta_rules
import ta_scan
import ta_sources_config
import ta_strip
import ta_undo
import ts_accept
import ts_prune
import ts_report
import ts_undo_state
from ak_album import AcquireLock
from ta_layout import ART_LAYOUT
from ta_types import (
    CropKind,
    Fetch,
    ProposalError,
    RunTool,
    StripUnavailableError,
    Which,
)

#: Mode names accepted by ``--mode``.
MODE_SCAN: Final = "scan"
MODE_FIND: Final = "find"
MODE_APPLY: Final = "apply"
MODE_UNDO: Final = "undo"
MODE_PRUNE: Final = "prune"
MODE_ACCEPT: Final = "accept"
ALL_MODES: Final = (
    MODE_SCAN,
    MODE_FIND,
    MODE_APPLY,
    MODE_UNDO,
    MODE_PRUNE,
    MODE_ACCEPT,
)

#: Each mode-specific option's attribute name, its flag, and the modes that take it.
#: The one source `refuse_misplaced` reads (`--json` and `--album` take every mode).
_MODE_OPTIONS: Final = (
    ("rules", "--rules", (MODE_SCAN, MODE_FIND, MODE_APPLY)),
    ("sources", "--sources", (MODE_FIND,)),
    ("force", "--force", (MODE_FIND,)),
    ("cover", "--cover", (MODE_APPLY,)),
    ("crop", "--crop", (MODE_APPLY,)),
    ("square", "--square", (MODE_APPLY,)),
    ("shrink", "--shrink", (MODE_APPLY,)),
    ("dry_run", "--dry-run", (MODE_APPLY, MODE_PRUNE, MODE_ACCEPT)),
    ("run_id", "--run-id", (MODE_UNDO,)),
    ("changed_list", "--changed-list", (MODE_APPLY, MODE_UNDO)),
    ("pending", "--pending", (MODE_UNDO,)),
    ("progress_lines", "--progress-lines", (MODE_APPLY, MODE_UNDO)),
)
#: What a refused strip tells the user to install. By hand, jpegtran comes from
#: libjpeg-turbo's tools: Homebrew's `jpeg-turbo`, apt's `libjpeg-turbo-progs`, and
#: dnf's `libjpeg-turbo-utils`.
JPEGTRAN_HINT: Final = (
    "install jpegtran (libjpeg-turbo 2.1 or later): "
    "brew install jpeg-turbo / apt install libjpeg-turbo-progs / dnf install libjpeg-turbo-utils"
)
_FIND_AGAIN: Final = "run --mode find again"

Notice = Callable[[str], None]
WriteStdout = Callable[[str], None]


@dataclass(frozen=True)
class Wiring:
    """External seams injected into mode handlers for testing."""

    acquire_lock: AcquireLock
    now: Callable[[], datetime]
    environ: Mapping[str, str]
    fetch: Fetch
    run: RunTool
    which: Which
    version: str


def project_version() -> str:
    """The project's version from the `pyproject.toml` two folders above this module."""
    manifest = Path(__file__).resolve().parents[2] / "pyproject.toml"
    with manifest.open("rb") as handle:
        version: str = tomllib.load(handle)["project"]["version"]
    return version


def real_wiring() -> Wiring:
    """Return production `Wiring`: the real lock, clock, environment, network, tools."""
    return Wiring(
        acquire_lock=run_lock.acquire,
        now=lambda: datetime.now(UTC),
        environ=os.environ,
        fetch=ta_http.real_fetch,
        run=ta_strip.real_run,
        which=shutil.which,
        version=project_version(),
    )


def _joined(modes: tuple[str, ...]) -> str:
    """``scan``, ``scan or apply``, ``scan, find, or apply``."""
    if len(modes) == 1:
        return modes[0]
    return f"{', '.join(modes[:-1])}{',' if len(modes) > 2 else ''} or {modes[-1]}"


def refuse_misplaced(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Call `parser.error` if any option does not belong to `args.mode`."""
    for name, flag, modes in _MODE_OPTIONS:
        if getattr(args, name) is not None and args.mode not in modes:
            parser.error(f"{flag} is only valid with --mode {_joined(modes)}")
    if args.crop is not None and args.cover is None and not args.square:
        parser.error("--crop needs --cover or --square: it only chooses a crop")
    if args.changed_list is not None and args.dry_run:
        parser.error("--changed-list cannot be used with --dry-run")
    if args.pending and args.run_id is not None:
        parser.error("--pending cannot be given with --run-id")
    if args.progress_lines and args.json:
        parser.error("--progress-lines cannot be given with --json")


def error_message(prog: str, error: Exception) -> str:
    """The plain sentence for a run that cannot go on, with the fix where one exists."""
    text = f"{prog}: {error}"
    if isinstance(error, ProposalError) and "find again" not in text:
        return f"{text}; {_FIND_AGAIN}"
    if isinstance(error, StripUnavailableError):
        return f"{text}; {JPEGTRAN_HINT}"
    return text


def _rules(args: argparse.Namespace, wiring: Wiring) -> ta_rules.ArtRules:
    """Load `[art]` from ``--rules`` or the default rules file."""
    return ta_rules.load_art_rules(args.rules, wiring.environ)


def _sources_path(args: argparse.Namespace) -> Path | None:
    """``--sources``, else `sources.toml` beside an explicit ``--rules`` when there is one."""
    return ta_sources_config.chosen_sources_path(args.sources, args.rules)


def _run_scan(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    _notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode scan`` (read-only, offline) and print the findings."""
    rules = _rules(args, wiring)
    scan = ta_scan.scan_art(ta_read.read_album(args.album, rules.sidecar_name), rules)
    with ak_exit.report_writes():
        write_stdout(ta_report.format_scan(scan, json_out=bool(args.json), prog=prog))
    return ak_exit.EXIT_OK


def _run_find(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode find``: search the sources and write a proposal."""
    rules = _rules(args, wiring)
    config = ta_sources_config.load_sources(_sources_path(args), wiring.environ)
    seams = ta_find.FindWiring(
        wiring.fetch,
        wiring.run,
        wiring.which,
        wiring.acquire_lock,
        wiring.now,
        wiring.version,
    )
    report = ta_find.find_album(
        args.album, rules, config, seams, force=bool(args.force)
    )
    with ak_exit.report_writes():
        write_stdout(ta_report.format_find(report, json_out=bool(args.json), prog=prog))
        if report.outcome is ta_find.FindOutcome.NO_QUERY:
            notice(f"{prog}: {report.notes[0]}")
            return ak_exit.EXIT_CANNOT_RUN
    return ak_exit.EXIT_OK


def _apply_options(args: argparse.Namespace) -> ta_plan.ApplyOptions:
    """The picture choices named on the command line."""
    return ta_plan.ApplyOptions(
        cover=args.cover,
        crop=None if args.crop is None else CropKind(args.crop),
        square=bool(args.square),
        shrink=bool(args.shrink),
    )


def _run_apply(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode apply`` (or ``--dry-run``), print the report, list the changes.

    With ``--progress-lines``, the run's record line and each track's count go to
    stdout as the run goes, and the counts line ends with the undo state after it
    (`ts_undo_state.undo_state_suffix`), measured before the report is written.
    """
    seams = ta_apply.ApplyWiring(
        wiring.acquire_lock, wiring.now, wiring.run, wiring.which
    )
    progress_out = (
        (lambda line: write_stdout(f"{line}\n"))
        if args.progress_lines and not args.dry_run
        else None
    )
    report = ta_apply.apply_album_art(
        args.album,
        _rules(args, wiring),
        _apply_options(args),
        seams,
        dry_run=bool(args.dry_run),
        progress=None if args.dry_run else notice,
        progress_out=progress_out,
    )
    # Read after the lock is released: harmless, since every undo re-runs the peer
    # check under the lock, and the counts are advisory.
    suffix: tuple[tuple[str, int], ...] = ()
    if args.progress_lines:
        suffix = ts_undo_state.undo_state_suffix(report.album, prog=prog, notice=notice)
        if report.plan.previews and not report.dry_run:
            suffix = (*suffix, ("previews", 1))
    with ak_exit.report_writes():
        written = ak_changed.write_changed_list(
            args.changed_list, lambda: report.changed_paths(report.album), notice
        )
        write_stdout(
            ta_report.format_apply(
                report, json_out=bool(args.json), prog=prog, counts_suffix=suffix
            )
        )
        if report.plan.refusal is not None:
            notice(f"{prog}: refused: {report.plan.refusal}")
            return ak_exit.EXIT_CANNOT_RUN
        return ak_exit.report_exit(report, prog, written, notice)


@dataclass(frozen=True)
class _UndoEnd:
    """An art undo as `ak_exit.report_exit` reads it: the tracks' record, both halves' errors."""

    record_error: str | None
    interrupted: bool
    has_errors: bool


def _record_line_writer(write_stdout: WriteStdout) -> Callable[[str], None]:
    """A callback writing a run id's ``backup:`` record line to stdout."""

    def announce(run_id: str) -> None:
        write_stdout(f"{ak_recorder.record_line(ART_LAYOUT, run_id)}\n")

    return announce


def _run_undo(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode undo``: restore the newest (or named) art run byte for byte.

    With ``--pending``, the newest art run not fully undone. With ``--progress-lines``,
    the run's record line goes to stdout before the undo starts, and the counts line
    ends with the undo state measured after it, before the report is written.
    """
    album = ak_album.resolve_album(args.album)
    announce = _record_line_writer(write_stdout) if args.progress_lines else None
    report = ta_undo.undo_album_art(
        album,
        args.run_id,
        wiring.acquire_lock,
        pending=bool(args.pending),
        announce=announce,
    )
    # Read after the lock is released: harmless, since every undo re-runs the peer
    # check under the lock, and the counts are advisory.
    suffix = (
        ts_undo_state.undo_state_suffix(album, prog=prog, notice=notice)
        if args.progress_lines
        else ()
    )
    with ak_exit.report_writes():
        written = ak_changed.write_changed_list(
            args.changed_list, lambda: report.changed_paths(album), notice
        )
        text = ta_report.format_undo(
            report,
            album=album,
            json_out=bool(args.json),
            prog=prog,
            counts_suffix=suffix,
        )
        write_stdout(text)
        end = _UndoEnd(
            report.tracks.record_error, report.tracks.interrupted, report.has_errors
        )
        return ak_exit.report_exit(end, prog, written, notice)


def _run_prune(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    _notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode prune`` (or ``--dry-run``) over the art run folder."""
    album = ak_album.resolve_album(args.album)
    report = ts_prune.prune_album(
        album,
        dry_run=bool(args.dry_run),
        acquire_lock=wiring.acquire_lock,
        layout=ART_LAYOUT,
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
    _notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Execute ``--mode accept`` (or ``--dry-run``): archive and remove the art runs."""
    album = ak_album.resolve_album(args.album)
    report = ts_accept.accept_album(
        album,
        dry_run=bool(args.dry_run),
        acquire_lock=wiring.acquire_lock,
        environ=wiring.environ,
        now=wiring.now(),
        layout=ART_LAYOUT,
    )
    with ak_exit.report_writes():
        write_stdout(
            ta_report.format_accept(
                report, album=album, json_out=bool(args.json), prog=prog
            )
        )
    if report.refused:
        return ak_exit.EXIT_CANNOT_RUN
    return ak_exit.EXIT_TRACK_ERRORS if report.error else ak_exit.EXIT_OK


_HANDLERS: Final[
    dict[
        str,
        Callable[[argparse.Namespace, Wiring, str, Notice, WriteStdout], int],
    ]
] = {
    MODE_SCAN: _run_scan,
    MODE_FIND: _run_find,
    MODE_APPLY: _run_apply,
    MODE_UNDO: _run_undo,
    MODE_PRUNE: _run_prune,
    MODE_ACCEPT: _run_accept,
}


def dispatch(
    args: argparse.Namespace,
    wiring: Wiring,
    prog: str,
    notice: Notice,
    write_stdout: WriteStdout,
) -> int:
    """Run the handler selected by `args.mode` and return its process exit code."""
    return _HANDLERS[args.mode](args, wiring, prog, notice, write_stdout)
