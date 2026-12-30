"""Put the album tool and shared libraries on ``sys.path`` for any sweep private module.

A private module that imports a shared library, one of the album tool's private modules,
or the album tool itself imports this first so it can be imported alone in an interpreter
whose path holds only ``src/``. The album tool's ``src/`` goes first on ``sys.path``,
then `ts_located` adds the shared libraries and `album_kit/src`, and `album`'s own folder
is verified with `tagsmith_project.confirm_from`.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ALBUM_DIR = Path(__file__).resolve().parents[2] / "album"
_ALBUM_SRC = str(_ALBUM_DIR / "src")
sys.path[:] = [_ALBUM_SRC, *(entry for entry in sys.path if entry != _ALBUM_SRC)]

import ts_located  # noqa: E402, F401 - puts tagsmith_project and shared libraries on sys.path
import tagsmith_project  # noqa: E402 - on sys.path through ts_located above

sys.path += [] if str(_ALBUM_DIR) in sys.path else [str(_ALBUM_DIR)]
tagsmith_project.confirm_from("album", _ALBUM_DIR)
