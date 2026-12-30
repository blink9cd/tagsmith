"""Put the art tool, the album tool, and the shared libraries on `sys.path` for fix.

A fix module imports this first so it can be imported alone in an interpreter whose
path holds only ``fix/src``. The album tool's and the art tool's ``src/`` folders go on
the path (fix runs both halves' own functions in process); `ta_located` then adds the
shared libraries, as the art tool's own modules do.
"""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_DIR = Path(__file__).resolve().parents[2]
_TOOL_SRCS = [str(_PROJECT_DIR / _tool / "src") for _tool in ("album", "art")]
# Append once, keeping each folder's earlier place if it is already on the path.
sys.path += [_src for _src in _TOOL_SRCS if _src not in sys.path]

import ta_located  # noqa: E402, F401 - puts the album tool and shared libraries on sys.path
