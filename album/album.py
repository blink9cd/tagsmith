#!/usr/bin/env python3
"""tagsmith album: inspect, normalize, back up, undo, prune, and accept album MP3 tags.

The entry point of the per-album CLI tool folder. Importing it adds ``src/`` and the
shared libraries listed in ``pyproject.toml`` to ``sys.path`` and
installs `ts_inflate` before any mutagen ID3 frame is parsed.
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
_READER_DIR = str(_PROJECT_DIR / "tagsmith_project")
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]

import tagsmith_project  # noqa: E402 - import follows the sys.path bootstrap above

tagsmith_project.add_shared_libraries(exit_on_failure=__name__ == "__main__")

import album_kit  # noqa: E402, F401 - puts album_kit/src on sys.path for bare imports
import ts_inflate  # noqa: E402 - import follows the sys.path bootstrap above

ts_inflate.install()

import ak_exit  # noqa: E402 - import follows the sys.path bootstrap above
import stdio_utf8  # noqa: E402 - import follows the sys.path bootstrap above
import ts_modes  # noqa: E402 - import follows the sys.path bootstrap above
from ak_exit import EXIT_CANNOT_RUN as EXIT_CANNOT_RUN  # noqa: E402 - re-export
from ak_exit import EXIT_INTERRUPTED as EXIT_INTERRUPTED  # noqa: E402 - re-export
from ak_exit import EXIT_OK as EXIT_OK  # noqa: E402 - re-export
from ak_exit import (  # noqa: E402 - re-export
    EXIT_RECORD_NOT_WRITTEN as EXIT_RECORD_NOT_WRITTEN,
)
from ak_exit import EXIT_TRACK_ERRORS as EXIT_TRACK_ERRORS  # noqa: E402 - re-export
from ts_errors import TagsmithError  # noqa: E402 - import follows bootstrap
from ts_modes import (  # noqa: E402 - import follows bootstrap
    ALL_MODES,
    MODE_SCAN,
    Wiring,
    real_wiring,
)

#: Help epilog stating prerequisites and typical run order.
EPILOG: Final = """\
Prerequisites:
  - Python >= 3.12 with mutagen installed (see pyproject.toml).
  - Optional rules file at $XDG_CONFIG_HOME/tagsmith/rules.toml
    (or ~/.config/tagsmith/rules.toml), or pass --rules <path>.
    Without a rules file, tagsmith runs in safe report-only mode.

Typical workflow:
  1. --mode scan                    Inspect non-standard fields and untypable characters.
  2. --mode apply --dry-run         Preview planned changes without writing anything.
  3. --mode apply                   Back up raw tag sections and apply rules atomically.
  4. --mode undo                    Restore exact pre-write MP3 bytes if needed.
  5. --mode prune | --mode accept   Clean up undone runs or archive and remove .tagsmith/.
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
    """Build the named-option CLI parser for `tagsmith album`."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Inspect and safely normalize an album's MP3 ID3 tags with lossless "
            "tag-section backups and undo."
        ),
        formatter_class=_HelpFormatter,
        epilog=EPILOG,
    )
    parser.add_argument(
        "--album",
        required=True,
        type=Path,
        help="Album folder to inspect or modify; every MP3 under it is a track.",
    )
    parser.add_argument(
        "--mode",
        choices=ALL_MODES,
        default=MODE_SCAN,
        help=(
            "scan: read-only inspection. apply: back up raw tag bytes and apply rules. "
            "undo: restore pre-write MP3 bytes losslessly. prune: remove unneeded run "
            "folders. accept: archive manifests to state dir and remove .tagsmith/."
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
        help="apply, prune, and accept only: preview actions without modifying disk.",
    )
    parser.add_argument(
        "--run-id",
        default=None,
        help="undo only: run ID inside .tagsmith/ to restore; newest run when omitted.",
    )
    parser.add_argument(
        "--pending",
        action="store_true",
        default=None,
        help=(
            "undo only: undo the newest run that is not fully undone, so a second "
            "undo moves on to the older run; refused with --run-id."
        ),
    )
    parser.add_argument(
        "--track",
        type=Path,
        default=None,
        help=(
            "scan, apply, and undo only: single MP3 under --album (undo also takes a "
            "renamed track's original name); all tracks when omitted."
        ),
    )
    parser.add_argument(
        "--changed-list",
        type=Path,
        default=None,
        help=(
            "apply and undo only: write the absolute final paths of modified MP3s "
            "(renamed names included; one per line) for optional downstream library "
            "tools; refused with --dry-run."
        ),
    )
    parser.add_argument(
        "--progress-lines",
        action="store_true",
        default=None,
        help=(
            "apply and undo only: for a program reading stdout through a pipe. Undo "
            "prints 'backup: .tagsmith/<run id>/' before it starts (apply always "
            "streams its own record and track lines), and both end the counts line "
            "with the undo state after the run ('undo tags N' and 'undo art N', each "
            "0 or 1 and both 0 when .tagsmith-health/genres/ holds the newest run, "
            "with 'undo identify 1' appended only when identify holds the newest "
            "pending run). Refused with --json."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=None,
        help="Emit the mode report as structured JSON on stdout.",
    )
    return parser


def _notice(text: str) -> None:
    """Write one progress or diagnostic line to stderr with unsafe chars escaped."""
    print(stdio_utf8.spell_unsafe(text), file=sys.stderr)


def _write_stdout(text: str) -> None:
    """Write *text* directly to stdout and flush."""
    sys.stdout.write(text)
    sys.stdout.flush()


def main(
    argv: Sequence[str] | None = None,
    *,
    wiring: Wiring | None = None,
    prog: str | None = None,
) -> int:
    """Parse CLI options, run the selected mode, and return its exit code."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    parser = build_parser(prog)
    args = parser.parse_args(argv)
    ts_modes.refuse_misplaced(parser, args)
    try:
        wired = wiring or real_wiring()
        return ts_modes.dispatch(args, wired, parser.prog, _notice, _write_stdout)
    except (TagsmithError, OSError) as error:
        ak_exit.last_notice(f"{parser.prog}: {error}", _notice)
        return EXIT_CANNOT_RUN
    except ak_exit.ReportNotWrittenError as error:
        return ak_exit.lost_report_exit(error, parser.prog, _notice)
    except KeyboardInterrupt:
        _notice(f"{parser.prog}: interrupted")
        return EXIT_INTERRUPTED


if __name__ == "__main__":  # pragma: no cover - CLI entry point; main() is tested
    sys.exit(main())
