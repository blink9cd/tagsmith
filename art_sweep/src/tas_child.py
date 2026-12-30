"""The art child's command line: `art.py --mode apply` on one album, named options only.

Locates ``art/art.py`` from this file (location-independent). The command line never
carries `--cover`, `--square`, `--shrink`, or `--crop`: each picture choice is a named,
per-album one, so the sweep runs only the picture-unchanged fixes.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Final

import tas_located  # noqa: F401 - puts the art and tag halves and album_kit on sys.path

#: The art tool's entry script, resolved from this module.
ART_SCRIPT: Final = Path(__file__).resolve().parents[2] / "art" / "art.py"


def build_art_argv(
    album: Path,
    *,
    rules: Path | None = None,
    dry_run: bool = False,
    changed_list: Path | None = None,
    python: str = sys.executable,
) -> list[str]:
    """Build the command line that runs `art.py --mode apply` on *album*."""
    argv = [python, str(ART_SCRIPT), "--album", str(album), "--mode", "apply"]
    if rules is not None:
        argv.extend(["--rules", str(rules)])
    if dry_run:
        argv.append("--dry-run")
    if changed_list is not None:
        argv.extend(["--changed-list", str(changed_list)])
    return argv
