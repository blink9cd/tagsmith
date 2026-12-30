"""The art half's `ToolLayout`: its own run folder, and the tag half's album lock.

Art runs live in ``<album>/.tagsmith-art/`` so an art undo never touches a tag run and
the reverse. The lock is the tag half's own file (``.tagsmith/lock``), so the two
halves never run on one album at once (spec section 3). The pending proposal lives in
``.tagsmith-art/.proposal/``, an entry prune and accept pass over.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ts_layout

#: Hidden folder under an album holding the art half's runs and its pending proposal;
#: the tag half documents the name, so it is imported, never retyped.
ART_RUN_FOLDER: Final = ts_layout.ART_RUN_FOLDER_NAME
#: The pending proposal's folder inside `ART_RUN_FOLDER`.
PROPOSAL_DIR: Final = ".proposal"
#: Previews of a refused `--square` or `--cover <file>`, beside `.proposal/`.
PREVIEWS_DIR: Final = ".previews"
#: The sidecar record beside each art run's `manifest.json`.
SIDECAR_RECORD: Final = "sidecar.json"

#: The art half's layout: its own runs, the tag half's lock. It is the tag half's view
#: of the art half (`ts_layout.ART_PEER_LAYOUT`) plus the entries only art writes, so
#: the two can never disagree on a name.
ART_LAYOUT: Final = dataclasses.replace(
    ts_layout.ART_PEER_LAYOUT, ignored_entries=frozenset({PROPOSAL_DIR, PREVIEWS_DIR})
)


def proposal_dir(album: Path) -> Path:
    """Return *album*'s pending-proposal folder (which may not exist)."""
    return album / ART_RUN_FOLDER / PROPOSAL_DIR


def previews_dir(album: Path) -> Path:
    """Return *album*'s preview folder (which may not exist)."""
    return album / ART_RUN_FOLDER / PREVIEWS_DIR
