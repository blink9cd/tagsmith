"""Put the album tool's modules and shared libraries on ``sys.path`` for identify modules.

An identify module imports this first so it can be imported alone in an interpreter
whose path holds only ``identify/src``. The album tool's ``src/`` goes after it
(identify reuses `ts_backup`, `ts_undo`, `ts_records`, and friends), then `ts_located`
adds the project's shared libraries and ``album_kit/src``, and importing `identify_kit`
puts ``identify_kit/src`` on ``sys.path`` for bare ``ik_*`` imports.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ALBUM_SRC = str(Path(__file__).resolve().parents[2] / "album" / "src")
if _ALBUM_SRC not in sys.path:
    sys.path.append(_ALBUM_SRC)

import ts_located  # noqa: E402, F401 - puts the shared libraries on sys.path
import identify_kit  # noqa: E402, F401 - puts identify_kit/src on sys.path
