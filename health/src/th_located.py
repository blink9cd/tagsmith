"""Put the album tool's modules and shared libraries on ``sys.path`` for health modules.

A private module under ``health/src/`` imports this first so it can be imported standalone
when only ``health/src/`` is on ``sys.path``. Adding ``album/src`` and importing
`ts_located` gives bare access to both `ts_*` helpers and the project's shared libraries
(``bounded_run``, ``album_kit``, ``library_walk``, ``stdio_utf8``, and friends).
"""

from __future__ import annotations

import sys
from pathlib import Path

_ALBUM_SRC = str(Path(__file__).resolve().parents[2] / "album" / "src")
sys.path += [] if _ALBUM_SRC in sys.path else [_ALBUM_SRC]

import ts_located  # noqa: E402, F401 - puts shared libraries and album_kit/src on sys.path
