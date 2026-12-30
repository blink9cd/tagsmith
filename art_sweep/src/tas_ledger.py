"""Where the art sweep's ledgers live: beside the tag sweep's, keyed by art's layout."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Final

import tas_located  # noqa: F401 - puts the art and tag halves and album_kit on sys.path
import ak_sweep_ledger
from ta_layout import ART_LAYOUT

#: Inserted before the ledger's suffix to name the find sweep's own ledger.
_FIND_SUFFIX: Final = "-find"


def ledger_path(library: Path, environ: Mapping[str, str]) -> Path:
    """The art apply sweep's ledger for *library*."""
    return ak_sweep_ledger.ledger_path(library, ART_LAYOUT, environ)


def find_ledger_path(library: Path, environ: Mapping[str, str]) -> Path:
    """The find sweep's ledger: the apply ledger's name with `-find` before `.jsonl`."""
    apply_ledger = ledger_path(library, environ)
    return apply_ledger.with_name(
        f"{apply_ledger.stem}{_FIND_SUFFIX}{apply_ledger.suffix}"
    )
