#!/usr/bin/env python3
"""tagsmith art-sweep: scan a library's cover art, collect proposals, apply safe fixes, or accept backups.

The entry point of the library-wide cover-art tool folder. Importing it adds ``src/``,
the art tool's and sweep tool's ``src/``, the album tool's modules, and the shared
libraries listed in ``pyproject.toml`` to ``sys.path``, and installs
`ts_inflate` before any mutagen ID3 frame is parsed. Only ``--mode find`` touches the
network. Confirming a cover proposal stays per album with ``tagsmith art --album <dir>``,
while ``--mode accept`` archives manifests and removes ``.tagsmith-art/`` backup folders.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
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

import tas_located  # noqa: E402, F401 - puts the art, sweep, and album modules on sys.path
import ts_inflate  # noqa: E402 - import follows the sys.path bootstrap above

ts_inflate.install()

import ak_changed  # noqa: E402 - import follows the sys.path bootstrap above
import ak_exit  # noqa: E402 - import follows the sys.path bootstrap above
import ak_sweep_base  # noqa: E402 - import follows the sys.path bootstrap above
import ak_sweep_run  # noqa: E402 - import follows the sys.path bootstrap above
import stdio_utf8  # noqa: E402 - import follows the sys.path bootstrap above
import ta_modes  # noqa: E402 - import follows the sys.path bootstrap above
import ta_rules  # noqa: E402 - import follows the sys.path bootstrap above
import ta_sources_config  # noqa: E402 - import follows the sys.path bootstrap above
import tas_accept  # noqa: E402 - import follows the sys.path bootstrap above
import tas_apply  # noqa: E402 - import follows the sys.path bootstrap above
import tas_find  # noqa: E402 - import follows the sys.path bootstrap above
import tas_report  # noqa: E402 - import follows the sys.path bootstrap above
import tas_scan  # noqa: E402 - import follows the sys.path bootstrap above
import ts_sweep_run  # noqa: E402 - import follows the sys.path bootstrap above
from ak_exit import EXIT_CANNOT_RUN as EXIT_CANNOT_RUN  # noqa: E402 - re-export
from ak_exit import EXIT_INTERRUPTED as EXIT_INTERRUPTED  # noqa: E402 - re-export
from ak_exit import EXIT_OK as EXIT_OK  # noqa: E402 - re-export
from ak_exit import (  # noqa: E402 - re-export
    EXIT_RECORD_NOT_WRITTEN as EXIT_RECORD_NOT_WRITTEN,
)
from ak_exit import EXIT_TRACK_ERRORS as EXIT_TRACK_ERRORS  # noqa: E402 - re-export
from ta_find import FindWiring  # noqa: E402 - import follows the sys.path bootstrap
from ts_errors import TagsmithError  # noqa: E402 - import follows bootstrap
from ts_sweep_run import ApplySweepOptions, SweepWiring  # noqa: E402 - import follows bootstrap

#: Mode names accepted by ``--mode``.
MODE_SCAN: Final = "scan"
MODE_FIND: Final = "find"
MODE_APPLY: Final = "apply"
MODE_ACCEPT: Final = "accept"
ALL_MODES: Final = (MODE_SCAN, MODE_FIND, MODE_APPLY, MODE_ACCEPT)

#: Each mode-specific option's attribute name, its flag, and the modes that take it.
#: The one source `refuse_misplaced` reads (`--library` and `--json` take every mode).
_MODE_OPTIONS: Final = (
    ("rules", "--rules", (MODE_SCAN, MODE_FIND, MODE_APPLY)),
    ("sources", "--sources", (MODE_FIND,)),
    ("dry_run", "--dry-run", (MODE_APPLY, MODE_ACCEPT)),
    ("limit", "--limit", (MODE_FIND, MODE_APPLY)),
    ("stop_after", "--stop-after", (MODE_FIND, MODE_APPLY)),
    ("restart", "--restart", (MODE_FIND, MODE_APPLY)),
    ("changed_list", "--changed-list", (MODE_APPLY,)),
)

#: Help epilog stating prerequisites and typical run order.
EPILOG: Final = """\
Prerequisites:
  - Python >= 3.12 with mutagen and Pillow installed (see pyproject.toml).
  - Library structured as <library>/<Artist>/<Album> containing MP3 files.
  - jpegtran (libjpeg-turbo 2.1 or later) for the lossless JPEG strip
    (e.g. brew install jpeg-turbo, apt install libjpeg-turbo-progs, or
    dnf install libjpeg-turbo-utils).
  - Optional [art] table in rules.toml, and sources.toml beside it (mode 600)
    for the Discogs token and source switches; --mode find is the only mode that
    uses the network.

Typical workflow:
  1. --mode scan                  Count what is wrong with covers across the library.
  2. --mode find                  Search the sources, paced across albums; list the
                                  albums holding a proposal to confirm.
  3. --mode apply --dry-run       Preview the picture-unchanged fixes.
  4. --mode apply                 Strip metadata and write sidecars, album by album.
  5. tagsmith art --album <dir>   Confirm one album's proposal, or square or shrink it.
  6. --mode accept                Archive manifests and remove .tagsmith-art/.
"""


@dataclass(frozen=True)
class Wiring:
    """External seams injected into the sweep for testing."""

    apply: SweepWiring
    find: FindWiring
    sleep: Callable[[float], None]
    clock: Callable[[], float]


class _HelpFormatter(
    argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter
):
    """Show auto-derived defaults for non-None optional flags, preserving epilog layout."""

    def _get_help_string(self, action: argparse.Action) -> str | None:
        """Omit misleading ``(default: None)`` on required or unset optional flags."""
        if action.required or action.default is None:
            return action.help
        return super()._get_help_string(action)


def real_wiring() -> Wiring:
    """Return production `Wiring`: the real child runner, network, tools, and clock."""
    art = ta_modes.real_wiring()
    return Wiring(
        apply=ts_sweep_run.real_wiring(),
        find=FindWiring(
            art.fetch, art.run, art.which, art.acquire_lock, art.now, art.version
        ),
        sleep=time.sleep,
        clock=time.monotonic,
    )


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    """Build the named-option CLI parser for `tagsmith art-sweep`."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Scan a music library's cover art read-only, collect cover proposals "
            "under each source's rate limit, apply picture-unchanged fixes, or "
            "accept art backup folders across the library."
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
            "scan: offline per-check counts. find: search the sources and list the "
            "albums holding a proposal. apply: resumable picture-unchanged fixes. "
            "accept: archive manifests and remove .tagsmith-art/."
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
            "find only: path to sources.toml (mode 600); defaults to the sources.toml "
            "beside --rules when there is one, else to the default sources.toml "
            "(every keyless source on when that is absent too)."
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
            "apply only: write the absolute paths of changed MP3s (one per line) "
            "for downstream library tools; refused with --dry-run."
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
    """``find``, ``find or apply``, ``scan, find, or apply``."""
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
    report: ts_sweep_run.ApplySweepReport | tas_find.FindSweepReport, prog: str
) -> int:
    """The exit code both sweep reports share: ledger, interrupt, errors, or ok."""
    if report.stop is ak_sweep_run.StopReason.LEDGER:
        return EXIT_RECORD_NOT_WRITTEN
    if report.stop is ak_sweep_run.StopReason.INTERRUPTED:
        _notice(f"{prog}: interrupted")
        return EXIT_INTERRUPTED
    return EXIT_TRACK_ERRORS if report.has_errors else EXIT_OK


def _run_scan(args: argparse.Namespace, wiring: Wiring, prog: str) -> int:
    """Execute ``--mode scan``: offline, read-only, exits 1 when an album was unreadable."""
    rules = ta_rules.load_art_rules(args.rules, wiring.apply.environ)
    scan = tas_scan.scan_library(args.library, rules, notice=_notice)
    with ak_exit.report_writes():
        _write_stdout(
            tas_report.format_scan_json(scan)
            if args.json
            else tas_report.format_scan_text(scan, prog=prog)
        )
    return EXIT_TRACK_ERRORS if scan.errors else EXIT_OK


def _run_find(args: argparse.Namespace, wiring: Wiring, prog: str) -> int:
    """Execute ``--mode find``: search each needing album, then list the proposals."""
    environ = wiring.apply.environ
    rules = ta_rules.load_art_rules(args.rules, environ)
    sources = ta_sources_config.chosen_sources_path(args.sources, args.rules)
    config = ta_sources_config.load_sources(sources, environ)
    options = tas_find.FindSweepOptions(
        environ=environ,
        clock=wiring.clock,
        sleep=wiring.sleep,
        limit=args.limit,
        pause_seconds=args.pause_seconds,
        stop_after=args.stop_after,
        restart=bool(args.restart),
        progress=_notice,
    )
    report = tas_find.run_find_sweep(args.library, rules, config, wiring.find, options)
    with ak_exit.report_writes():
        _write_stdout(
            tas_report.format_find_json(report)
            if args.json
            else tas_report.format_find_text(report, prog=prog)
        )
    return _stop_exit(report, prog)


def _run_apply(args: argparse.Namespace, wiring: Wiring, prog: str) -> int:
    """Execute ``--mode apply``: the shared resumable sweep with art's child."""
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
    report = tas_apply.run_apply_sweep(
        options, wiring.apply, _notice, run=wiring.find.run, which=wiring.find.which
    )
    with ak_exit.report_writes():
        _write_stdout(
            ts_sweep_run.format_apply_sweep_json(report)
            if args.json
            else ts_sweep_run.format_apply_sweep_text(report, prog=prog)
        )
    if report.changed_list_error is not None:
        _notice(f"{prog}: {report.changed_list_error}")
        return EXIT_RECORD_NOT_WRITTEN
    return _stop_exit(report, prog)


def _run_accept(args: argparse.Namespace, wiring: Wiring, prog: str) -> int:
    """Execute ``--mode accept`` (or ``--dry-run``): archive and remove `.tagsmith-art/`."""
    accept_wiring = tas_accept.AcceptWiring(
        acquire_lock=wiring.find.acquire_lock,
        now=wiring.find.now,
        environ=wiring.apply.environ,
    )
    tally = tas_accept.run_accept_sweep(
        args.library,
        dry_run=bool(args.dry_run),
        wiring=accept_wiring,
        prog=prog,
        emit=None if args.json else _write_stdout,
        notice=_notice,
    )
    with ak_exit.report_writes():
        text = (
            tas_accept.format_accept_sweep_json(args.library, tally)
            if args.json
            else tas_accept.format_accept_sweep_text(tally)
        )
        _write_stdout(text)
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
