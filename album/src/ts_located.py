"""Put the shared libraries on ``sys.path`` for any of the album tool's private modules.

A private module that imports a shared library imports this first so it can be imported
alone in an interpreter whose path holds only ``src/``. The project's manifest reader
sits in ``tagsmith_project/`` two levels above this file; it goes first on ``sys.path``
so no same-named module can shadow it, adds every folder listed in
``[tool.tagsmith].shared_libraries``, and imports ``album_kit`` so ``album_kit/src`` is
on ``sys.path`` for bare ``ak_*`` imports.
"""

from __future__ import annotations

import sys
from pathlib import Path

_READER_DIR = str(Path(__file__).resolve().parents[2] / "tagsmith_project")
sys.path[:] = [_READER_DIR, *(entry for entry in sys.path if entry != _READER_DIR)]

import tagsmith_project  # noqa: E402 - import follows the sys.path bootstrap above

tagsmith_project.add_shared_libraries()

import album_kit  # noqa: E402, F401 - puts album_kit/src on sys.path for bare imports
