"""Put the art tool, the sweep tool, the album tool, and shared libraries on `sys.path`.

An art-sweep module imports this first so it can be imported alone in an interpreter
whose path holds only ``art_sweep/src``. The art tool's and the sweep tool's ``src/``
folders go on the path (the sweep reuses `ta_find`, `ta_read`, `ts_sweep_ledger`, and
the apply loop in `ts_sweep_run`); `ta_located` and `ts_sweep_located` then add the album
tool's modules and the shared libraries, each as the tool's own modules do.
"""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_DIR = Path(__file__).resolve().parents[2]
_TOOL_SRCS = [str(_PROJECT_DIR / _tool / "src") for _tool in ("sweep", "art")]
# Append once, keeping each folder's earlier place if it is already on the path.
sys.path += [_src for _src in _TOOL_SRCS if _src not in sys.path]

import ta_located  # noqa: E402, F401 - puts the album tool and shared libraries on sys.path
import ts_sweep_located  # noqa: E402, F401 - puts the album tool first and checks it
