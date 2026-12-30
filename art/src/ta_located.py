"""Put the album tool's modules and the shared libraries on ``sys.path`` for art modules.

An art module imports this first so it can be imported alone in an interpreter whose
path holds only ``art/src``. The album tool's ``src/`` goes after it (the art half
reuses `ts_backup`, `ts_undo`, `ts_records` and friends), then `ts_located` adds the
project's shared libraries and ``album_kit/src``.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ALBUM_SRC = str(Path(__file__).resolve().parents[2] / "album" / "src")
if _ALBUM_SRC not in sys.path:
    sys.path.append(_ALBUM_SRC)

import ts_located  # noqa: E402, F401 - puts the shared libraries on sys.path
