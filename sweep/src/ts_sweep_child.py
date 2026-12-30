"""Album child argv builder and `ak_sweep_child.run_child` wrapper for tagsmith sweep.

Locates `projects/tagsmith/album/album.py` relative to this file (location-independent),
constructs named-option `argv` lists for `--mode apply`, and delegates bounded process
execution to `ak_sweep_child.run_child`.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import ts_sweep_located  # noqa: F401 - puts album and shared libraries on sys.path
import ak_sweep_child
from ak_sweep_child import ChildEnv, ChildResult

#: Sibling per-album CLI script resolved relative to this module.
ALBUM_SCRIPT: Final = Path(__file__).resolve().parents[2] / "album" / "album.py"
#: Default per-album child timeout in seconds.
DEFAULT_CHILD_TIMEOUT_S: Final = 600.0


def build_album_argv(
    album: Path,
    *,
    rules: Path | None = None,
    dry_run: bool = False,
    changed_list: Path | None = None,
    python: str = sys.executable,
) -> list[str]:
    """Build the named-option command line to run `album.py --mode apply` on *album*."""
    argv = [
        python,
        str(ALBUM_SCRIPT),
        "--album",
        str(album),
        "--mode",
        "apply",
    ]
    if rules is not None:
        argv.extend(["--rules", str(rules)])
    if dry_run:
        argv.append("--dry-run")
    if changed_list is not None:
        argv.extend(["--changed-list", str(changed_list)])
    return argv


def run_album_child(
    argv: Sequence[str],
    timeout_s: float = DEFAULT_CHILD_TIMEOUT_S,
    *,
    env: ChildEnv = None,
) -> ChildResult:
    """Run one `album.py` child process bounded by *timeout_s* via `ak_sweep_child`."""
    return ak_sweep_child.run_child(argv, timeout_s, env=env)
