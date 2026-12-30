#!/usr/bin/env python3
"""tagsmith sweep: library-wide read-only scan, resumable apply, and accept CLI.

The entry point of the library sweep tool folder. Importing it adds ``src/``,
``album/src``, and the shared libraries listed in ``pyproject.toml``
to ``sys.path``, and installs `ts_inflate` before any mutagen ID3 frame is parsed.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

#: Private modules folder beside this entry point.
SRC_DIR: Final = Path(__file__).resolve().parent / "src"
sys.path.insert(0, str(SRC_DIR))

_PROJECT_DIR = Path(__file__).resolve().parents[1]
_ALBUM_SRC = str(_PROJECT_DIR / "album" / "src")
sys.path[:] = [_ALBUM_SRC, *(entry for entry in sys.path if entry != _ALBUM_SRC)]
_READER_DIR = str(_PROJECT_DIR / "tagsmith_project")
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]

import tagsmith_project  # noqa: E402 - import follows the sys.path bootstrap above

tagsmith_project.add_shared_libraries(exit_on_failure=__name__ == "__main__")

import album_kit  # noqa: E402, F401 - puts album_kit/src on sys.path for bare imports
import ts_inflate  # noqa: E402 - import follows the sys.path bootstrap above

ts_inflate.install()

import ak_changed  # noqa: E402 - import follows bootstrap
import ak_exit  # noqa: E402 - import follows bootstrap
import ak_sweep_base  # noqa: E402 - import follows bootstrap
import ak_sweep_run  # noqa: E402 - import follows bootstrap
import stdio_utf8  # noqa: E402 - import follows bootstrap
import ts_rules  # noqa: E402 - import follows bootstrap
import ts_sweep_accept  # noqa: E402 - import follows bootstrap
import ts_sweep_run  # noqa: E402 - import follows bootstrap
import ts_sweep_scan  # noqa: E402 - import follows bootstrap
from ak_exit import EXIT_CANNOT_RUN as EXIT_CANNOT_RUN  # noqa: E402 - re-export
from ak_exit import EXIT_INTERRUPTED as EXIT_INTERRUPTED  # noqa: E402 - re-export
from ak_exit import EXIT_OK as EXIT_OK  # noqa: E402 - re-export
from ak_exit import (  # noqa: E402 - re-export
    EXIT_RECORD_NOT_WRITTEN as EXIT_RECORD_NOT_WRITTEN,
)
from ak_exit import EXIT_TRACK_ERRORS as EXIT_TRACK_ERRORS  # noqa: E402 - re-export
from ts_errors import TagsmithError  # noqa: E402 - import follows bootstrap
from ts_sweep_accept import AcceptWiring, real_accept_wiring  # noqa: E402
from ts_sweep_run import ApplySweepOptions, SweepWiring, real_wiring  # noqa: E402

#: Mode names accepted by ``--mode``.
MODE_SCAN: Final = "scan"
MODE_APPLY: Final = "apply"
MODE_ACCEPT: Final = "accept"
ALL_MODES: Final = (MODE_SCAN, MODE_APPLY, MODE_ACCEPT)

#: Modes that accept `--rules` and `--dry-run`.
_RULES_MODES: Final = frozenset({MODE_SCAN, MODE_APPLY})
_DRY_RUN_MODES: Final = frozenset({MODE_APPLY, MODE_ACCEPT})

#: Help epilog stating prerequisites and typical run order.
EPILOG: Final = """\
Prerequisites:
  - Python >= 3.12 with mutagen installed (see pyproject.toml).
  - Library structured as <library>/<Artist>/<Album> containing MP3 files.
  - Optional rules file at $XDG_CONFIG_HOME/tagsmith/rules.toml
    (or ~/.config/tagsmith/rules.toml), or pass --rules <path>.
    Without a rules file, tagsmith runs in safe report-only mode.

Typical workflow:
  1. --mode scan                    Aggregate non-standard fields and untypable characters.
  2. --mode apply --dry-run         Preview dirty albums without modifying disk or ledger.
  3. --mode apply                   Run resumable per-album backups and tag updates.
  4. --mode accept                  Archive manifests to state dir and remove .tagsmith/.
"""


class _HelpFormatter(
    argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter
):
    """Show auto-derived defaults for non-None optional flags, preserving epilog layout."""

    def _get_help_string(self, action: argparse.Action) -> str | None:
        """Omit misleading ``(default: None)`` on required or unset optional flags."""
        if action.required or action.default is None:
            return action.help
        return super()._get_help_string(action)


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    """Build the named-option CLI parser for `tagsmith sweep`."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Scan a music library read-only, run a resumable per-album tag apply sweep, "
            "or accept backup folders across the library."
        ),
        formatter_class=_HelpFormatter,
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
            "scan: read-only library aggregation. apply: resumable per-album apply "
            "sweep over dirty albums. accept: archive manifests and remove .tagsmith/."
        ),
    )
    parser.add_argument(
        "--rules",
        type=Path,
        default=None,
        help=(
            "scan and apply only: path to rules.toml; defaults to "
            "$XDG_CONFIG_HOME/tagsmith/rules.toml or built-in safe defaults."
        ),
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
        help="apply only: stop after visiting at most this many dirty albums.",
    )
    parser.add_argument(
        "--pause-seconds",
        type=ak_sweep_base.seconds,
        default=0.0,
        help="apply only: seconds to pause between visited albums.",
    )
    parser.add_argument(
        "--stop-after",
        type=ak_sweep_base.positive_int,
        default=None,
        help="apply only: stop after this many consecutive album failures or timeouts.",
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        default=None,
        help="apply only: ignore prior ledger records and start fresh.",
    )
    parser.add_argument(
        "--changed-list",
        type=Path,
        default=None,
        help=(
            "apply only: write union of modified MP3 absolute paths (one per line) "
            "for optional downstream library tools; refused with --dry-run."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=None,
        help="Emit the mode report as structured JSON on stdout.",
    )
    return parser


def refuse_misplaced(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    """Call `parser.error` if any option is incompatible with `args.mode`."""
    mode: str = args.mode
    if args.rules is not None and mode not in _RULES_MODES:
        parser.error("--rules is only valid with --mode scan or apply")
    if args.dry_run and mode not in _DRY_RUN_MODES:
        parser.error("--dry-run is only valid with --mode apply or accept")
    if args.limit is not None and mode != MODE_APPLY:
        parser.error("--limit is only valid with --mode apply")
    if args.pause_seconds != 0.0 and mode != MODE_APPLY:
        parser.error("--pause-seconds is only valid with --mode apply")
    if args.stop_after is not None and mode != MODE_APPLY:
        parser.error("--stop-after is only valid with --mode apply")
    if args.restart and mode != MODE_APPLY:
        parser.error("--restart is only valid with --mode apply")
    if args.changed_list is not None:
        if mode != MODE_APPLY:
            parser.error("--changed-list is only valid with --mode apply")
        if args.dry_run:
            parser.error("--changed-list cannot be used with --dry-run")


def _notice(text: str) -> None:
    """Write one progress or diagnostic line to stderr with unsafe chars escaped."""
    print(stdio_utf8.spell_unsafe(text), file=sys.stderr)


def _write_stdout(text: str) -> None:
    """Write *text* directly to stdout and flush."""
    sys.stdout.write(text)
    sys.stdout.flush()


def _apply_exit_code(report: ts_sweep_run.ApplySweepReport, prog: str) -> int:
    """Map an `ApplySweepReport` to its CLI exit code and emit any final notice."""
    if report.stop is ak_sweep_run.StopReason.LEDGER:
        return EXIT_RECORD_NOT_WRITTEN
    if report.changed_list_error is not None:
        _notice(f"{prog}: {report.changed_list_error}")
        return EXIT_RECORD_NOT_WRITTEN
    if report.stop is ak_sweep_run.StopReason.INTERRUPTED:
        _notice(f"{prog}: interrupted")
        return EXIT_INTERRUPTED
    if report.has_errors:
        return EXIT_TRACK_ERRORS
    return EXIT_OK


def _dispatch(
    args: argparse.Namespace,
    prog: str,
    sweep_wiring: SweepWiring,
    accept_wiring: AcceptWiring,
) -> int:
    """Execute the validated sweep mode and return its exit code."""
    mode: str = args.mode
    if mode == MODE_SCAN:
        rules = ts_rules.load_rules(args.rules, sweep_wiring.environ)
        report = ts_sweep_scan.scan_library(args.library, rules, notice=_notice)
        with ak_exit.report_writes():
            text = (
                ts_sweep_scan.format_library_scan_json(report)
                if args.json
                else ts_sweep_scan.format_library_scan_text(report, prog=prog)
            )
            _write_stdout(text)
        return EXIT_TRACK_ERRORS if report.errors else EXIT_OK

    if mode == MODE_APPLY:
        options = ApplySweepOptions(
            library=args.library,
            rules_path=args.rules,
            dry_run=bool(args.dry_run),
            limit=args.limit,
            pause_s=args.pause_seconds,
            stop_after=args.stop_after,
            restart=bool(args.restart),
            changed_list=args.changed_list,
        )
        apply_report = ts_sweep_run.run_apply_sweep(options, sweep_wiring, _notice)
        with ak_exit.report_writes():
            text = (
                ts_sweep_run.format_apply_sweep_json(apply_report)
                if args.json
                else ts_sweep_run.format_apply_sweep_text(apply_report, prog=prog)
            )
            _write_stdout(text)
        return _apply_exit_code(apply_report, prog)

    tally = ts_sweep_accept.run_accept_sweep(
        args.library,
        dry_run=bool(args.dry_run),
        wiring=accept_wiring,
        prog=prog,
        emit=None if args.json else _write_stdout,
        notice=_notice,
    )
    with ak_exit.report_writes():
        text = (
            ts_sweep_accept.format_accept_sweep_json(args.library, tally)
            if args.json
            else ts_sweep_accept.format_accept_sweep_text(tally)
        )
        _write_stdout(text)
    return EXIT_TRACK_ERRORS if tally.failed else EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    sweep_wiring: SweepWiring | None = None,
    accept_wiring: AcceptWiring | None = None,
    prog: str | None = None,
) -> int:
    """Parse CLI options, run the selected sweep mode, and return its exit code."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    parser = build_parser(prog)
    args = parser.parse_args(argv)
    refuse_misplaced(parser, args)
    try:
        return _dispatch(
            args,
            parser.prog,
            sweep_wiring or real_wiring(),
            accept_wiring or real_accept_wiring(),
        )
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
