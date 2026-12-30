#!/usr/bin/env python3
"""tagsmith art: check, find, and safely fix one album's cover art, with undo.

The entry point of the per-album cover-art tool folder. Importing it adds ``src/`` and
the shared libraries listed in ``pyproject.toml`` to ``sys.path`` and
installs `ts_inflate` before any mutagen ID3 frame is parsed. Only ``--mode find``
touches the network.
"""

from __future__ import annotations

import argparse
import os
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

import ta_located  # noqa: E402, F401 - puts the album tool's modules on sys.path
import ts_inflate  # noqa: E402 - import follows the sys.path bootstrap above

ts_inflate.install()

import ak_exit  # noqa: E402 - import follows the sys.path bootstrap above
import stdio_utf8  # noqa: E402 - import follows the sys.path bootstrap above
import ta_modes  # noqa: E402 - import follows the sys.path bootstrap above
from ak_exit import EXIT_CANNOT_RUN as EXIT_CANNOT_RUN  # noqa: E402 - re-export
from ak_exit import EXIT_INTERRUPTED as EXIT_INTERRUPTED  # noqa: E402 - re-export
from ak_exit import EXIT_OK as EXIT_OK  # noqa: E402 - re-export
from ak_exit import (  # noqa: E402 - re-export
    EXIT_RECORD_NOT_WRITTEN as EXIT_RECORD_NOT_WRITTEN,
)
from ak_exit import EXIT_TRACK_ERRORS as EXIT_TRACK_ERRORS  # noqa: E402 - re-export
from ta_modes import ALL_MODES, MODE_SCAN, Wiring, real_wiring  # noqa: E402
from ts_errors import TagsmithError  # noqa: E402 - import follows bootstrap

#: Help epilog stating prerequisites and typical run order.
EPILOG: Final = """\
Prerequisites:
  - Python >= 3.12 with mutagen and Pillow installed (see pyproject.toml).
  - jpegtran (libjpeg-turbo 2.1 or later) for the lossless JPEG strip
    (e.g. brew install jpeg-turbo, apt install libjpeg-turbo-progs, or
    dnf install libjpeg-turbo-utils).
  - Optional [art] table in rules.toml, and sources.toml beside it (mode 600)
    for the Discogs token and source switches.

Typical workflow:
  1. --mode scan                       Report what is wrong with the album's cover.
  2. --mode find                       Search the sources; write a proposal to review.
  3. --mode apply --dry-run            Preview; add --cover candidate to use the proposal.
  4. --mode apply [--cover ...]        Back up, write, and record; --square/--shrink as asked.
  5. --mode undo                       Restore every track and sidecar byte for byte.
  6. --mode prune | --mode accept      Clean up undone runs, or archive and remove
                                       .tagsmith-art/ (discarding a pending proposal).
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
    """Build the named-option CLI parser for `tagsmith art`."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Check, find, and safely fix an album's cover art, with undo.",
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
            "scan: read-only check of the cover. find: search the sources and write a "
            "proposal. apply: back up, then fix tracks and sidecar. undo: restore a "
            "run byte for byte. prune: remove unneeded run folders. accept: archive "
            "manifests and remove .tagsmith-art/."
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
        "--force",
        action="store_true",
        default=None,
        help="find only: search even when the album's cover is fine.",
    )
    parser.add_argument(
        "--cover",
        default=None,
        help=(
            "apply only: the cover to write: 'candidate' (the proposal), "
            "'preview' (the saved source from a refused big mismatch; pair with "
            "--crop), 'track:<name>' (that track's cover), 'common' (the cover most "
            "tracks share; its shape is kept unless --square), or an image file."
        ),
    )
    parser.add_argument(
        "--crop",
        choices=("center", "split"),
        default=None,
        help="apply only: how to crop a big mismatch; needs --cover or --square.",
    )
    parser.add_argument(
        "--square",
        action="store_true",
        default=None,
        help="apply only: make the cover square (never padded).",
    )
    parser.add_argument(
        "--shrink",
        action="store_true",
        default=None,
        help="apply only: shrink an oversized cover, never below the minimum size.",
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
        help="undo only: run ID inside .tagsmith-art/ to restore; newest when omitted.",
    )
    parser.add_argument(
        "--pending",
        action="store_true",
        default=None,
        help=(
            "undo only: undo the newest art run that is not fully undone, so a "
            "second undo moves on to the older run; refused with --run-id."
        ),
    )
    parser.add_argument(
        "--changed-list",
        type=Path,
        default=None,
        help=(
            "apply and undo only: write the absolute paths of changed MP3s (one per "
            "line) for downstream library tools; refused with --dry-run."
        ),
    )
    parser.add_argument(
        "--progress-lines",
        action="store_true",
        default=None,
        help=(
            "apply and undo only: for a program reading stdout through a pipe. Both "
            "print 'backup: .tagsmith-art/<run id>/' before they start (apply not on "
            "a dry run), apply prints 'track N of M' after each track, and both end "
            "the counts line with the undo state after the run ('undo tags N' and "
            "'undo art N', each 0 or 1 and both 0 when .tagsmith-health/genres/ holds "
            "the newest run, with 'undo identify 1' appended only when identify holds "
            "the newest pending run), a refused apply's included (plus 'previews 1' "
            "when crop previews were written). Refused with --json."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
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
    parser = build_parser(prog or os.path.basename(sys.argv[0]) or None)
    args = parser.parse_args(argv)
    ta_modes.refuse_misplaced(parser, args)
    try:
        wired = wiring or real_wiring()
        return ta_modes.dispatch(args, wired, parser.prog, _notice, _write_stdout)
    except (TagsmithError, OSError) as error:
        ak_exit.last_notice(ta_modes.error_message(parser.prog, error), _notice)
        return EXIT_CANNOT_RUN
    except ak_exit.ReportNotWrittenError as error:
        return ak_exit.lost_report_exit(error, parser.prog, _notice)
    except KeyboardInterrupt:
        _notice(f"{parser.prog}: interrupted")
        return EXIT_INTERRUPTED


if __name__ == "__main__":  # pragma: no cover - CLI entry point; main() is tested
    sys.exit(main())
