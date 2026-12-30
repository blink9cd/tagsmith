#!/usr/bin/env python3
"""tagsmith identify: identify an album via AcoustID/MusicBrainz and apply tags safely.

The entry point of the per-album identification tool folder. Importing it adds ``src/``
and the shared libraries listed in ``pyproject.toml`` to ``sys.path``
and installs `ts_inflate` before any mutagen ID3 frame is parsed. Only ``--mode find``
(without ``--dismiss``) and ``--mode apply --mbid`` touch the network.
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

import ti_located  # noqa: E402, F401 - puts album/src and shared libs on sys.path
import ts_inflate  # noqa: E402 - import follows bootstrap above

ts_inflate.install()

import ak_exit  # noqa: E402 - import follows bootstrap above
import help_formatter  # noqa: E402 - import follows bootstrap above
import stdio_utf8  # noqa: E402 - import follows bootstrap above
import ti_modes  # noqa: E402 - import follows bootstrap above
from ak_exit import EXIT_CANNOT_RUN as EXIT_CANNOT_RUN  # noqa: E402 - re-export
from ak_exit import EXIT_INTERRUPTED as EXIT_INTERRUPTED  # noqa: E402 - re-export
from ak_exit import EXIT_OK as EXIT_OK  # noqa: E402 - re-export
from ak_exit import (  # noqa: E402 - re-export
    EXIT_RECORD_NOT_WRITTEN as EXIT_RECORD_NOT_WRITTEN,
)
from ak_exit import EXIT_TRACK_ERRORS as EXIT_TRACK_ERRORS  # noqa: E402 - re-export
from ti_modes import ALL_MODES, MODE_SCAN, Wiring, real_wiring  # noqa: E402
from ts_errors import TagsmithError  # noqa: E402 - import follows bootstrap

#: Help epilog stating prerequisites and typical run order.
EPILOG: Final = """\
Prerequisites:
  - Python >= 3.12 with mutagen installed (see pyproject.toml).
  - Optional fpcalc (Chromaprint) on PATH and acoustid_api_key in mode-0600
    sources.toml (or $XDG_CONFIG_HOME/albumsmith/secrets.toml) for audio
    fingerprinting; falls back to MusicBrainz search when absent.
  - Optional [identify] table in rules.toml.

Typical workflow:
  1. --mode scan                       Inspect existing tags and MusicBrainz IDs.
  2. --mode find                       Rank candidates and write .proposal/proposal.json.
  3. --mode apply --dry-run            Preview tag updates without changing files.
  4. --mode apply [--candidate N]      Back up, write ID3v2.4 + MBIDs, verify audio.
  5. --mode undo                       Restore every track byte for byte.
  6. --mode prune | --mode accept      Clean up undone runs or remove .tagsmith-identify/.
"""


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    """Build the named-option CLI parser for `tagsmith identify`."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Identify an album via AcoustID and MusicBrainz, preview diffs, and "
            "safely apply ID3v2.4 tags with lossless undo."
        ),
        formatter_class=help_formatter.RawNoneHidingFormatter,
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
            "scan: read-only check of tags and MBIDs. find: search AcoustID/MusicBrainz "
            "and write a proposal (or clear it with --dismiss). apply: back up and write "
            "ID3v2.4 metadata. undo: restore a run byte for byte. prune: remove unneeded "
            "run folders. accept: archive manifests and remove .tagsmith-identify/."
        ),
    )
    parser.add_argument(
        "--rules",
        type=Path,
        default=None,
        help=(
            "scan, find, and apply only: path to rules.toml; defaults to "
            "$XDG_CONFIG_HOME/tagsmith/rules.toml or built-in defaults."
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
        "--candidate",
        type=int,
        default=None,
        help="apply only: 0-based index into .proposal/proposal.json candidates.",
    )
    parser.add_argument(
        "--mbid",
        default=None,
        help="find and apply only: explicit MusicBrainz release UUID or release URL.",
    )
    parser.add_argument(
        "--dismiss",
        action="store_true",
        default=None,
        help="find only: clear .tagsmith-identify/.proposal/ without network access.",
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
        help="undo only: run ID inside .tagsmith-identify/ to restore; newest when omitted.",
    )
    parser.add_argument(
        "--pending",
        action="store_true",
        default=None,
        help=(
            "undo only: undo the newest identify run not fully undone; "
            "refused with --run-id."
        ),
    )
    parser.add_argument(
        "--changed-list",
        type=Path,
        default=None,
        help=(
            "apply and undo only: write absolute paths of changed MP3s (one per line); "
            "refused with --dry-run."
        ),
    )
    parser.add_argument(
        "--progress-lines",
        action="store_true",
        default=None,
        help=(
            "apply and undo only: emit 'backup: .tagsmith-identify/<run-id>/', "
            "'track N of M', and undo-state suffix fields on stdout; refused with --json."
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
    ti_modes.refuse_misplaced(parser, args)
    try:
        wired = wiring or real_wiring()
        return ti_modes.dispatch(args, wired, parser.prog, _notice, _write_stdout)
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
