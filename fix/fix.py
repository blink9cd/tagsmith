#!/usr/bin/env python3
"""tagsmith fix: one album's tag fixes, then its picture-unchanged art fixes, in one run.

The entry point of the fix tool folder, the one action the Dock app runs per dropped
album. Importing it adds ``src/``, both halves' modules, and the shared libraries
listed in ``pyproject.toml`` to ``sys.path``, and installs `ts_inflate`
before any mutagen ID3 frame is parsed. Only the find step touches the network.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Sequence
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

import tf_located  # noqa: E402, F401 - puts both halves' modules on sys.path
import ts_inflate  # noqa: E402 - import follows the sys.path bootstrap above

ts_inflate.install()

import ak_changed  # noqa: E402 - import follows the sys.path bootstrap above
import ak_exit  # noqa: E402 - import follows the sys.path bootstrap above
import stdio_utf8  # noqa: E402 - import follows the sys.path bootstrap above
import ta_modes  # noqa: E402 - import follows the sys.path bootstrap above
import ta_rules  # noqa: E402 - import follows the sys.path bootstrap above
import ta_sources_config  # noqa: E402 - import follows the sys.path bootstrap above
import tf_report  # noqa: E402 - import follows the sys.path bootstrap above
import tf_steps  # noqa: E402 - import follows the sys.path bootstrap above
import ts_rules  # noqa: E402 - import follows the sys.path bootstrap above
import ts_undo_state  # noqa: E402 - import follows the sys.path bootstrap above
from ta_modes import Wiring, real_wiring  # noqa: E402
from ts_errors import TagsmithError  # noqa: E402 - import follows bootstrap

#: Help epilog stating prerequisites and what the run does.
EPILOG: Final = """\
Prerequisites:
  - Python >= 3.12 with mutagen and Pillow installed (see pyproject.toml).
  - jpegtran (libjpeg-turbo 2.1 or later) for the lossless JPEG strip; without it
    the strip is skipped and noted.
  - Optional rules.toml ([art] included) and sources.toml beside it (mode 600).

Steps, in order, each taking and releasing the album lock:
  1. album --mode apply      The tag fixes.
  2. art --mode apply        The picture-unchanged art fixes (no cover option).
  3. art --mode find         Only when the cover is missing or under the minimum.
  4. the square previews     Only for a big mismatch: both crops, nothing changed.
Undo each half with album --mode undo and art --mode undo (art first).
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
    """Build the named-option CLI parser for `tagsmith fix`."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Fix one album's tags, then its picture-unchanged art, look for a cover "
            "when it is missing or too small, and preview a big mismatch's crops."
        ),
        formatter_class=_HelpFormatter,
        epilog=EPILOG,
    )
    parser.add_argument(
        "--album",
        required=True,
        type=Path,
        help="Album folder to fix; every MP3 under it is a track.",
    )
    parser.add_argument(
        "--rules",
        type=Path,
        default=None,
        help=(
            "Path to rules.toml, read by both halves; defaults to "
            "$XDG_CONFIG_HOME/tagsmith/rules.toml or built-in safe defaults."
        ),
    )
    parser.add_argument(
        "--sources",
        type=Path,
        default=None,
        help=(
            "Path to sources.toml (mode 600) for find; defaults to the sources.toml "
            "beside --rules when there is one, else to the default sources.toml "
            "(every keyless source on when that is absent too)."
        ),
    )
    parser.add_argument(
        "--changed-list",
        type=Path,
        default=None,
        help=(
            "Write the absolute final paths of modified MP3s from either half "
            "(renamed names included; one per line) for optional downstream library tools."
        ),
    )
    parser.add_argument(
        "--progress-lines",
        action="store_true",
        default=None,
        help=(
            "For a program reading stdout through a pipe: print "
            "'record: .tagsmith/fix/<run id>/' first, 'tags: track N of M' and "
            "'art: track N of M' per track, a line naming each stage that counts no "
            "tracks, then the report, its counts line ending with the result in "
            "words. Refused with --json."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Emit the report as structured JSON on stdout.",
    )
    return parser


def _notice(text: str) -> None:
    """Write one diagnostic line to stderr with unsafe chars escaped."""
    print(stdio_utf8.spell_unsafe(text), file=sys.stderr)


def _write_stdout(text: str) -> None:
    """Write *text* directly to stdout and flush."""
    sys.stdout.write(text)
    sys.stdout.flush()


def _emitter(wanted: bool) -> Callable[[str], None]:
    """Where progress lines go: stdout when *wanted*, else nowhere.

    A line that cannot be written once the run began is a lost report, never a run
    that could not start.
    """

    def emit(line: str) -> None:
        if not wanted:
            return
        try:
            _write_stdout(f"{stdio_utf8.spell_unsafe(line)}\n")
        except OSError as error:
            raise ak_exit.report_not_written(error) from error

    return emit


def _changed_paths(report: tf_steps.FixReport) -> tuple[str, ...]:
    """Union of absolute final paths of MP3s changed by either half."""
    paths: list[str] = []
    if report.tags is not None:
        paths.extend(report.tags.changed_paths(report.album))
    if report.art is not None:
        paths.extend(report.art.changed_paths(report.album))
    return tuple(dict.fromkeys(paths))


def _run(args: argparse.Namespace, wiring: Wiring, prog: str) -> int:
    """Load the rules and sources, run the steps, print the report, return the exit code."""
    rules = ts_rules.load_rules(args.rules, wiring.environ)
    art_rules = ta_rules.load_art_rules(args.rules, wiring.environ)
    sources_path = ta_sources_config.chosen_sources_path(args.sources, args.rules)
    sources = ta_sources_config.load_sources(sources_path, wiring.environ)
    report = tf_steps.run_fix(
        args.album,
        rules,
        art_rules,
        sources,
        wiring,
        emit=_emitter(bool(args.progress_lines)),
    )
    changed_error = ak_changed.save_changed_list(
        args.changed_list,
        _changed_paths(report),
        lambda line: _notice(f"{prog}: {line}"),
    )
    # Read after the lock is released: harmless, since every undo re-runs the peer
    # check under the lock, and the counts are advisory.
    suffix = ts_undo_state.undo_state_suffix(report.album, prog=prog, notice=_notice)
    with ak_exit.report_writes():
        _write_stdout(
            tf_report.format_json(report, counts_suffix=suffix)
            if args.json
            else tf_report.format_text(
                report,
                prog=prog,
                counts_suffix=suffix,
                result=bool(args.progress_lines),
            )
        )
        for failed in report.step_errors:
            _notice(f"{prog}: {failed.step}: {failed.message}")
        if report.record_error is not None:
            _notice(f"{prog}: {report.record_error}")
        for problem in report.detail_problems:
            _notice(f"{prog}: {problem}")
        if changed_error is not None:
            _notice(f"{prog}: {changed_error}")
        if report.interrupted:
            _notice(f"{prog}: interrupted; each half's manifest records its tracks")
    if changed_error is not None:
        return ak_exit.EXIT_RECORD_NOT_WRITTEN
    return tf_report.exit_code(report)


def main(
    argv: Sequence[str] | None = None,
    *,
    wiring: Wiring | None = None,
    prog: str | None = None,
) -> int:
    """Parse CLI options, run the fix, and return its exit code."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    parser = build_parser(prog or os.path.basename(sys.argv[0]) or None)
    args = parser.parse_args(argv)
    if args.progress_lines and args.json:
        parser.error("--progress-lines cannot be given with --json")
    try:
        return _run(args, wiring or real_wiring(), parser.prog)
    except (TagsmithError, OSError) as error:
        ak_exit.last_notice(ta_modes.error_message(parser.prog, error), _notice)
        return ak_exit.EXIT_CANNOT_RUN
    except ak_exit.ReportNotWrittenError as error:
        return ak_exit.lost_report_exit(error, parser.prog, _notice)
    except KeyboardInterrupt:
        _notice(f"{parser.prog}: interrupted")
        return ak_exit.EXIT_INTERRUPTED


if __name__ == "__main__":  # pragma: no cover - CLI entry point; main() is tested
    sys.exit(main())
