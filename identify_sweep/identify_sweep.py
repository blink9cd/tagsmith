#!/usr/bin/env python3
"""tagsmith identify-sweep: scan MBIDs, find proposals, apply clear winners, or accept backups.

The entry point of the library-wide identification tool folder. Importing it adds
``src/``, the identify, sweep, and album tools' modules, and the shared libraries listed
in ``pyproject.toml`` to ``sys.path``, and installs `ts_inflate` before
any mutagen ID3 frame is parsed. Only ``--mode find`` touches the network (through one
shared `MusicBrainzPacer` across albums). ``--mode apply`` runs strictly offline over
existing `.tagsmith-identify/.proposal/proposal.json` files and refuses with exit code
``2`` unless ``[identify].auto_apply = true`` in ``rules.toml`` or ``--auto-apply`` is
passed.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

#: Private modules folder beside this entry point.
SRC_DIR: Final = Path(__file__).resolve().parent / "src"
sys.path.insert(0, str(SRC_DIR))

_PROJECT_DIR = Path(__file__).resolve().parents[1]
_READER_DIR = str(_PROJECT_DIR / "tagsmith_project")
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]

import tagsmith_project  # noqa: E402 - import follows the sys.path bootstrap above

tagsmith_project.add_shared_libraries(exit_on_failure=__name__ == "__main__")

import tis_located  # noqa: E402, F401 - puts identify, sweep, album, and shared libs on path
import ts_inflate  # noqa: E402 - import follows the sys.path bootstrap above

ts_inflate.install()

import ak_accept  # noqa: E402 - import follows the sys.path bootstrap above
import ak_changed  # noqa: E402 - import follows the sys.path bootstrap above
import ak_exit  # noqa: E402 - import follows the sys.path bootstrap above
import ak_sweep_base  # noqa: E402 - import follows the sys.path bootstrap above
import ak_sweep_run  # noqa: E402 - import follows the sys.path bootstrap above
import help_formatter  # noqa: E402 - import follows the sys.path bootstrap above
import identify_kit  # noqa: E402 - import follows the sys.path bootstrap above
import ik_clients  # noqa: E402 - import follows the sys.path bootstrap above
import run_lock  # noqa: E402 - import follows the sys.path bootstrap above
import stdio_utf8  # noqa: E402 - import follows the sys.path bootstrap above
import ti_config  # noqa: E402 - import follows the sys.path bootstrap above
import ti_modes  # noqa: E402 - import follows the sys.path bootstrap above
import tis_accept  # noqa: E402 - import follows the sys.path bootstrap above
import tis_apply  # noqa: E402 - import follows the sys.path bootstrap above
import tis_find  # noqa: E402 - import follows the sys.path bootstrap above
import tis_report  # noqa: E402 - import follows the sys.path bootstrap above
import tis_scan  # noqa: E402 - import follows the sys.path bootstrap above
from ak_album import AcquireLock  # noqa: E402 - import follows bootstrap
from ak_exit import EXIT_CANNOT_RUN as EXIT_CANNOT_RUN  # noqa: E402 - re-export
from ak_exit import EXIT_INTERRUPTED as EXIT_INTERRUPTED  # noqa: E402 - re-export
from ak_exit import EXIT_OK as EXIT_OK  # noqa: E402 - re-export
from ak_exit import (  # noqa: E402 - re-export
    EXIT_RECORD_NOT_WRITTEN as EXIT_RECORD_NOT_WRITTEN,
)
from ak_exit import EXIT_TRACK_ERRORS as EXIT_TRACK_ERRORS  # noqa: E402 - re-export
from ts_errors import TagsmithError  # noqa: E402 - import follows bootstrap

#: Mode names accepted by ``--mode``.
MODE_SCAN: Final = "scan"
MODE_FIND: Final = "find"
MODE_APPLY: Final = "apply"
MODE_ACCEPT: Final = "accept"
ALL_MODES: Final = (MODE_SCAN, MODE_FIND, MODE_APPLY, MODE_ACCEPT)

#: Mode-specific options enforced by `refuse_misplaced`.
_MODE_OPTIONS: Final = (
    ("rules", "--rules", (MODE_SCAN, MODE_FIND, MODE_APPLY)),
    ("sources", "--sources", (MODE_FIND,)),
    ("auto_apply", "--auto-apply", (MODE_APPLY,)),
    ("force", "--force", (MODE_FIND,)),
    ("dry_run", "--dry-run", (MODE_APPLY, MODE_ACCEPT)),
    ("limit", "--limit", (MODE_FIND, MODE_APPLY)),
    ("stop_after", "--stop-after", (MODE_FIND, MODE_APPLY)),
    ("restart", "--restart", (MODE_FIND, MODE_APPLY)),
    ("changed_list", "--changed-list", (MODE_APPLY,)),
)

#: Help epilog stating prerequisites and typical two-phase run order.
EPILOG: Final = """\
Prerequisites:
  - Python >= 3.12 with mutagen installed (see pyproject.toml).
  - Library structured as <library>/<Artist>/<Album> containing MP3 files.
  - Optional fpcalc (Chromaprint) on PATH and acoustid_api_key in mode-0600
    sources.toml (or $XDG_CONFIG_HOME/albumsmith/secrets.toml) for audio
    fingerprinting; --mode find falls back to MusicBrainz search when absent.
  - Optional [identify] table in rules.toml; --mode find is the sole online pass.

Typical workflow:
  1. --mode scan                    Count missing MBIDs and pending proposals.
  2. --mode find                    Query AcoustID/MusicBrainz under shared pacing
                                    and save .tagsmith-identify/.proposal/proposal.json.
  3. --mode apply --auto-apply --dry-run
                                    Preview offline application of clear winners.
  4. --mode apply --auto-apply      Apply clear winners offline (auto_pick_mbid set);
                                    leave ambiguous proposals for per-album review.
  5. tagsmith identify --album <dir>
                                    Review or apply an ambiguous proposal manually.
  6. --mode accept                  Archive manifests and remove .tagsmith-identify/.
"""


@dataclass(frozen=True)
class Wiring:
    """External seams injected into the sweep for deterministic testing."""

    acquire_lock: AcquireLock
    now: Callable[[], datetime]
    environ: Mapping[str, str]
    version: str
    sleep: Callable[[float], None]
    clock: Callable[[], float]
    run_fn: ik_clients.RunFn | None = None
    fetch_fn: ik_clients.FetchFn | None = None
    which_fn: identify_kit.WhichFn | None = None
    albumsmith_secrets_path: Path | None = None
    delete: ak_accept.Delete | None = None


def real_wiring() -> Wiring:
    """Return production `Wiring` bound to real locks, clock, environment, and network."""
    return Wiring(
        acquire_lock=run_lock.acquire,
        now=lambda: datetime.now(UTC),
        environ=os.environ,
        version=ti_modes.project_version(),
        sleep=time.sleep,
        clock=time.monotonic,
    )


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    """Build the named-option CLI parser for `tagsmith identify-sweep`."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Scan a music library's MusicBrainz IDs, collect identification proposals "
            "under one shared MusicBrainz pacer, apply clear winners strictly offline, "
            "or accept .tagsmith-identify/ backup folders."
        ),
        formatter_class=help_formatter.RawNoneHidingFormatter,
        epilog=EPILOG,
    )
    parser.add_argument(
        "--library",
        required=True,
        type=ak_sweep_base.absolute_path,
        help="Root directory of the music library (<library>/<Artist>/<Album>).",
    )
    parser.add_argument(
        "--mode",
        choices=ALL_MODES,
        default=MODE_SCAN,
        help=(
            "scan: offline MBID and pending-proposal counts. find: online search under "
            "shared pacing. apply: offline apply of clear winners (requires opt-in). "
            "accept: archive manifests and remove .tagsmith-identify/."
        ),
    )
    parser.add_argument(
        "--rules",
        type=Path,
        default=None,
        help=(
            "scan, find, and apply only: path to rules.toml; defaults to "
            "$XDG_CONFIG_HOME/tagsmith/rules.toml or built-in safe defaults."
        ),
    )
    parser.add_argument(
        "--sources",
        type=Path,
        default=None,
        help=(
            "find only: path to mode-0600 sources.toml holding acoustid_api_key; "
            "defaults to sources.toml beside --rules or default rules.toml, then "
            "falls back to albumsmith/secrets.toml."
        ),
    )
    parser.add_argument(
        "--auto-apply",
        action="store_true",
        default=None,
        help="apply only: opt in to applying auto-picked proposals without rules.toml.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        default=None,
        help="find only: search even albums that already carry consistent MBIDs.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=None,
        help="apply and accept only: preview actions without modifying disk or ledger.",
    )
    parser.add_argument(
        "--limit",
        type=ak_sweep_base.positive_int,
        default=None,
        help="find and apply only: stop after visiting at most this many albums.",
    )
    parser.add_argument(
        "--pause-seconds",
        type=ak_sweep_base.seconds,
        default=0.0,
        help="find and apply only: seconds to pause between visited albums.",
    )
    parser.add_argument(
        "--stop-after",
        type=ak_sweep_base.positive_int,
        default=None,
        help="find and apply only: stop after this many consecutive album failures.",
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        default=None,
        help="find and apply only: ignore prior ledger records and start fresh.",
    )
    parser.add_argument(
        "--changed-list",
        type=Path,
        default=None,
        help=(
            "apply only: write absolute paths of changed MP3s (one per line); "
            "refused with --dry-run."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=None,
        help="Emit the mode report as structured JSON on stdout.",
    )
    return parser


def _joined(modes: tuple[str, ...]) -> str:
    """Format mode tuples as prose: ``find``, ``find or apply``, ``scan, find, or apply``."""
    if len(modes) == 1:
        return modes[0]
    return f"{', '.join(modes[:-1])}{',' if len(modes) > 2 else ''} or {modes[-1]}"


def refuse_misplaced(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Call `parser.error` if any option does not belong to `args.mode`."""
    for name, flag, modes in _MODE_OPTIONS:
        if getattr(args, name) not in (None, False) and args.mode not in modes:
            parser.error(f"{flag} is only valid with --mode {_joined(modes)}")
    if args.pause_seconds != 0.0 and args.mode not in (MODE_FIND, MODE_APPLY):
        parser.error("--pause-seconds is only valid with --mode find or apply")
    if args.changed_list is not None and args.dry_run:
        parser.error("--changed-list cannot be used with --dry-run")


def _notice(text: str) -> None:
    """Write one progress or diagnostic line to stderr with unsafe chars escaped."""
    print(stdio_utf8.spell_unsafe(text), file=sys.stderr)


def _write_stdout(text: str) -> None:
    """Write *text* directly to stdout and flush."""
    sys.stdout.write(text)
    sys.stdout.flush()


def _stop_exit(
    report: tis_find.FindSweepReport | tis_apply.ApplySweepReport, prog: str
) -> int:
    """Map sweep stop reasons and errors to standard exit codes."""
    if report.stop is ak_sweep_run.StopReason.LEDGER:
        return EXIT_RECORD_NOT_WRITTEN
    if report.stop is ak_sweep_run.StopReason.INTERRUPTED:
        _notice(f"{prog}: interrupted")
        return EXIT_INTERRUPTED
    return EXIT_TRACK_ERRORS if report.has_errors else EXIT_OK


def _run_scan(args: argparse.Namespace, wiring: Wiring, prog: str) -> int:
    """Execute ``--mode scan`` offline and read-only."""
    settings = ti_config.load_identify_settings(args.rules, wiring.environ)
    scan = tis_scan.scan_library_identify(
        args.library, rules_digest=settings.digest(), notice=_notice
    )
    with ak_exit.report_writes():
        _write_stdout(
            tis_report.format_scan_json(scan)
            if args.json
            else tis_report.format_scan_text(scan, prog=prog)
        )
    return EXIT_TRACK_ERRORS if scan.errors else EXIT_OK


def _run_find(args: argparse.Namespace, wiring: Wiring, prog: str) -> int:
    """Execute ``--mode find`` online under one shared `MusicBrainzPacer`."""
    settings = ti_config.load_identify_settings(args.rules, wiring.environ)
    sources = ti_config.chosen_sources_path(args.sources, args.rules)
    api_key = ti_config.load_acoustid_key(
        sources,
        environ=wiring.environ,
        albumsmith_secrets_path=wiring.albumsmith_secrets_path,
    )
    contact = ti_config.load_contact(sources, environ=wiring.environ)
    find_wiring = tis_find.FindSweepWiring(
        acquire_lock=wiring.acquire_lock,
        now=wiring.now,
        version=wiring.version,
        run_fn=wiring.run_fn,
        fetch_fn=wiring.fetch_fn,
        which_fn=wiring.which_fn,
    )
    options = tis_find.FindSweepOptions(
        environ=wiring.environ,
        rules_path=args.rules,
        clock=wiring.clock,
        sleep=wiring.sleep,
        limit=args.limit,
        pause_seconds=args.pause_seconds,
        stop_after=args.stop_after,
        restart=bool(args.restart),
        force=bool(args.force),
        progress=_notice,
    )
    report = tis_find.run_find_sweep(
        args.library,
        settings,
        api_key=api_key,
        wiring=find_wiring,
        options=options,
        contact=contact,
    )
    with ak_exit.report_writes():
        _write_stdout(
            tis_report.format_find_json(report)
            if args.json
            else tis_report.format_find_text(report, prog=prog)
        )
    return _stop_exit(report, prog)


def _run_apply(args: argparse.Namespace, wiring: Wiring, prog: str) -> int:
    """Execute ``--mode apply`` strictly offline over clear-winner proposals."""
    options = tis_apply.ApplySweepOptions(
        library=args.library,
        rules_path=args.rules,
        auto_apply=bool(args.auto_apply),
        dry_run=bool(args.dry_run),
        limit=args.limit,
        pause_seconds=args.pause_seconds,
        stop_after=args.stop_after,
        restart=bool(args.restart),
        changed_list=args.changed_list,
    )
    apply_wiring = tis_apply.ApplySweepWiring(
        acquire_lock=wiring.acquire_lock,
        now=wiring.now,
        environ=wiring.environ,
        version=wiring.version,
        clock=wiring.clock,
        sleep=wiring.sleep,
    )
    report = tis_apply.run_apply_sweep(options, apply_wiring, _notice)
    with ak_exit.report_writes():
        _write_stdout(
            tis_report.format_apply_json(report)
            if args.json
            else tis_report.format_apply_text(report, prog=prog)
        )
    if report.changed_list_error is not None:
        _notice(f"{prog}: {report.changed_list_error}")
        return EXIT_RECORD_NOT_WRITTEN
    return _stop_exit(report, prog)


def _run_accept(args: argparse.Namespace, wiring: Wiring, prog: str) -> int:
    """Execute ``--mode accept`` (or ``--dry-run``) over `.tagsmith-identify/`."""
    accept_wiring = tis_accept.AcceptWiring(
        acquire_lock=wiring.acquire_lock,
        now=wiring.now,
        environ=wiring.environ,
        delete=wiring.delete,
    )
    tally = tis_accept.run_accept_sweep(
        args.library,
        dry_run=bool(args.dry_run),
        wiring=accept_wiring,
        prog=prog,
        emit=None if args.json else _write_stdout,
        notice=_notice,
    )
    with ak_exit.report_writes():
        _write_stdout(
            tis_accept.format_accept_sweep_json(args.library, tally)
            if args.json
            else tis_accept.format_accept_sweep_text(tally)
        )
    return EXIT_TRACK_ERRORS if tally.failed else EXIT_OK


_HANDLERS: Final[dict[str, Callable[[argparse.Namespace, Wiring, str], int]]] = {
    MODE_SCAN: _run_scan,
    MODE_FIND: _run_find,
    MODE_APPLY: _run_apply,
    MODE_ACCEPT: _run_accept,
}


def _dispatch(args: argparse.Namespace, wiring: Wiring, prog: str) -> int:
    """Run the handler selected by `args.mode` and return its exit code."""
    return _HANDLERS[args.mode](args, wiring, prog)


def main(
    argv: Sequence[str] | None = None,
    *,
    wiring: Wiring | None = None,
    prog: str | None = None,
) -> int:
    """Parse CLI options, run the selected sweep mode, and return its exit code."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    parser = build_parser(prog or os.path.basename(sys.argv[0]) or None)
    args = parser.parse_args(argv)
    refuse_misplaced(parser, args)
    try:
        return _dispatch(args, wiring or real_wiring(), parser.prog)
    except (
        TagsmithError,
        ak_sweep_base.SweepLockError,
        ak_changed.ChangedListError,
        OSError,
    ) as error:
        ak_exit.last_notice(f"{parser.prog}: {error}", _notice)
        return EXIT_CANNOT_RUN
    except ak_exit.ReportNotWrittenError as error:
        return ak_exit.lost_report_exit(error, parser.prog, _notice)
    except KeyboardInterrupt:
        _notice(f"{parser.prog}: interrupted")
        return EXIT_INTERRUPTED


if __name__ == "__main__":  # pragma: no cover - CLI entry point; main() is tested
    sys.exit(main())
