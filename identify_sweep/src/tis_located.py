"""Put the identify tool, sweep tool, album tool, and shared libraries on `sys.path`.

An identify-sweep module imports this first so it can be imported alone in an interpreter
whose path holds only ``identify_sweep/src``. Both ``identify/src`` and ``sweep/src`` are
appended (preserving any earlier position); `ti_located` and `ts_sweep_located` then add
the album tool's modules, `identify_kit`, and the shared libraries.
"""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_DIR = Path(__file__).resolve().parents[2]
_TOOL_SRCS = [str(_PROJECT_DIR / _tool / "src") for _tool in ("sweep", "identify")]
# Append once, keeping each folder's earlier place if it is already on the path.
sys.path += [_src for _src in _TOOL_SRCS if _src not in sys.path]

import ti_located  # noqa: E402, F401 - puts album/src, identify_kit, and shared libs on path
import ts_sweep_located  # noqa: E402, F401 - puts album/src first and confirms it
