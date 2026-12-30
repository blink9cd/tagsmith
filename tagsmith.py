#!/usr/bin/env python3
"""tagsmith: one command for the tag hygiene tools: album, art, art-sweep, fix, health, identify, identify-sweep, and sweep.

A thin dispatcher. Its parser knows only the command name and `--version`. Everything
after the command goes untouched to that tool's `main()`, whose own parser and
companion doc stay the authority on its options. Each tool still runs alone as its own
folder's entry script (`album/album.py`, `art_sweep/art_sweep.py` for `art-sweep`).
Only the chosen tool is imported, so `tagsmith album` never loads `sweep`'s code.

Importing it puts the shared libraries named in `pyproject.toml` on `sys.path` through
the manifest reader in `tagsmith_project/`.
"""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import MappingProxyType
from typing import Final, Protocol

_HERE = Path(__file__).resolve().parent
_READER_DIR = str(_HERE / "tagsmith_project")
# Put the project's manifest reader first so no same-named module can shadow it.
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]

import tagsmith_project  # noqa: E402 - import follows the sys.path bootstrap above

tagsmith_project.add_shared_libraries(exit_on_failure=__name__ == "__main__")

import stdio_utf8  # noqa: E402 - import follows the sys.path bootstrap above

#: Each command and the tool folder (and entry module) that answers it.
COMMANDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "album": "album",
        "art": "art",
        "art-sweep": "art_sweep",
        "fix": "fix",
        "health": "health",
        "identify": "identify",
        "identify-sweep": "identify_sweep",
        "sweep": "sweep",
    }
)
#: One-line summary per command shown in the dispatcher's `--help`.
_SUMMARIES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "album": "inspect, normalize, back up, undo, prune, and accept one album's MP3 tags",
        "art": "check, find, and safely fix one album's cover art, with undo",
        "art-sweep": "scan a library's cover art, collect proposals, or apply safe fixes",
        "fix": "one album's tag fixes, then its art fixes, a cover search, and previews",
        "health": "check audio integrity, MP3Gain loudness, duplicates, and genres, with undo",
        "identify": "identify one album via AcoustID/MusicBrainz and apply tags, with undo",
        "identify-sweep": "scan a library's MBIDs, find proposals, apply clear winners, or accept backups",
        "sweep": "scan a library read-only, run a resumable apply sweep, or accept backups",
    }
)


class ToolMain(Protocol):
    """A sub-tool's `main` callable: arguments, program name, and exit code."""

    def __call__(
        self, argv: Sequence[str] | None = ..., *, prog: str | None = ...
    ) -> int:
        """Run the tool with *argv*, naming itself *prog*, and return its exit code."""


def _load_main(command: str) -> ToolMain:
    """Import the chosen sub-tool's entry module from its folder and return its `main`."""
    name = COMMANDS[command]
    tool_dir = _HERE / name
    folder = str(tool_dir)
    if folder not in sys.path:
        sys.path.insert(0, folder)
    tagsmith_project.confirm_from(name, tool_dir, exit_on_failure=True)
    module = importlib.import_module(name)
    tool: ToolMain = module.main
    return tool


def _parser() -> argparse.ArgumentParser:
    """Build the dispatcher's own CLI parser (command name and `--version` only)."""
    parser = stdio_utf8.EscapingArgumentParser(
        description="Inspect, normalize, and safely edit an album's or library's MP3 ID3 tags.",
        epilog=(
            "Run `%(prog)s COMMAND --help` for a command's own options. "
            "Prerequisites: the Python release named by requires-python and the "
            "pinned [project].dependencies in the pyproject.toml beside this file; "
            "each command's own --help names anything more it needs."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {tagsmith_project.project_version()}",
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    for name in COMMANDS:
        commands.add_parser(name, add_help=False, help=_SUMMARIES[name])
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch the chosen sub-tool with the remaining arguments and return its exit code."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    args = list(sys.argv[1:] if argv is None else argv)
    # Only the first argument belongs to the dispatcher; everything after the command
    # (including `--help`) is forwarded untouched to the sub-tool.
    parser = _parser()
    namespace = parser.parse_args(args[:1])
    try:
        tool = _load_main(namespace.command)
    except tagsmith_project.SharedLibraryError as error:
        tagsmith_project.exit_with(error)
    return tool(args[1:], prog=f"{parser.prog} {namespace.command}")


if __name__ == "__main__":  # pragma: no cover - CLI entry point; main() is tested
    sys.exit(main())
