"""Where the identify sweep's ledgers live, keyed by `IDENTIFY_PEER_LAYOUT`.

Both ledgers live under ``$XDG_STATE_HOME/tagsmith-identify/sweep/``: the apply ledger
``ledger-<16hex>.jsonl`` and the find ledger ``ledger-<16hex>-find.jsonl``, matching the
art sweep's naming contract.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Final

import tis_located  # noqa: F401 - puts identify, sweep, album, and shared libs on path
import ak_sweep_ledger
from ts_layout import IDENTIFY_PEER_LAYOUT

#: Inserted before the ledger's suffix to name the find sweep's own ledger.
_FIND_SUFFIX: Final = "-find"


def ledger_path(library: Path, environ: Mapping[str, str]) -> Path:
    """Return the identify apply sweep's ledger path for *library*."""
    return ak_sweep_ledger.ledger_path(library, IDENTIFY_PEER_LAYOUT, environ)


def find_ledger_path(library: Path, environ: Mapping[str, str]) -> Path:
    """Return the find sweep's ledger path: apply stem plus ``-find`` before `.jsonl`."""
    apply_ledger = ledger_path(library, environ)
    return apply_ledger.with_name(
        f"{apply_ledger.stem}{_FIND_SUFFIX}{apply_ledger.suffix}"
    )
