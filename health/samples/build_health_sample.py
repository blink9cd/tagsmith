#!/usr/bin/env python3
"""Build a synthetic album and `rules.toml` for hand-verifying `tagsmith health`.

Creates ``<output>/Album/`` with two silent MP3 tracks carrying near-duplicate genres
(``Punk-Pop`` and ``Pop Punk``) and ``<output>/rules.toml`` with ``[health]`` and
``[genres]`` sections. Every name and tag is invented; no real audio or personal data is
included.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from mutagen.id3 import ID3, TALB, TCON, TIT2, TPE1

_PROJECT_DIR = Path(__file__).resolve().parents[2]
_READER_DIR = str(_PROJECT_DIR / "tagsmith_project")
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]

import tagsmith_project  # noqa: E402 - import follows sys.path bootstrap

tagsmith_project.add_shared_libraries(exit_on_failure=__name__ == "__main__")

import stdio_utf8  # noqa: E402 - import follows sys.path bootstrap

_EXIT_OK: Final = 0
_EXIT_USAGE: Final = 2
#: Minimal valid MPEG1 Layer3 silent frame (417 bytes).
_AUDIO_FRAME: Final = b"\xff\xfb\x90\x00" + bytes(413)
#: Sample `rules.toml` exercising `[health]` and `[genres]`.
_SAMPLE_RULES: Final = """\
schema = 1

[health]
gain_target_db = 99.0
fake_320_min_kbps = 256
fake_320_cutoff_hz = 16500

[genres]
canonical = ["Pop Punk", "Rock"]

[genres.map]
"Punk-Pop" = "Pop Punk"
"""


def _write_track(path: Path, title: str, genre: str) -> None:
    """Write one silent MP3 track with invented tags and *genre*."""
    path.write_bytes(_AUDIO_FRAME * 4)
    tags = ID3()
    tags.add(TPE1(encoding=3, text=["Example Band"]))
    tags.add(TALB(encoding=3, text=["Health Sample Album"]))
    tags.add(TIT2(encoding=3, text=[title]))
    tags.add(TCON(encoding=3, text=[genre]))
    tags.save(path, v2_version=4)


def build_sample(output: Path) -> None:
    """Create *output* holding `Album/` and `rules.toml`."""
    album = output / "Album"
    album.mkdir(parents=True)
    _write_track(album / "01 First Song.mp3", "First Song", "Punk-Pop")
    _write_track(album / "02 Second Song.mp3", "Second Song", "Pop Punk")
    (output / "rules.toml").write_bytes(_SAMPLE_RULES.encode("utf-8"))


class _HelpFormatter(argparse.ArgumentDefaultsHelpFormatter):
    """Show defaults on optional flags without stamping `(default: None)` on required ones."""

    def _get_help_string(self, action: argparse.Action) -> str | None:
        """Return `action.help` unchanged for required options (Python < 3.13 guard)."""
        if action.required:
            return action.help
        return super()._get_help_string(action)


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    """Build the named-option parser."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description="Build a synthetic album and rules.toml for tagsmith health.",
        formatter_class=_HelpFormatter,
        epilog="Prerequisites: Python >= 3.12 with mutagen installed.",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Output folder to create; refused when it already exists.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Build the sample folder named by `--output`; return 0, or 2 if it exists."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    args = build_parser().parse_args(argv)
    if os.path.lexists(args.output):
        print(f"{args.output} exists; choose a folder that does not", file=sys.stderr)
        return _EXIT_USAGE
    build_sample(args.output)
    print(f"built {args.output}")
    return _EXIT_OK


if __name__ == "__main__":  # pragma: no cover - CLI entry point; main() is tested
    sys.exit(main())
