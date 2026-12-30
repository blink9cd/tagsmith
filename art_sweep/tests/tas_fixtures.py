"""Shared builders for the art sweep's tests: libraries of tiny synthetic albums.

Every picture is drawn in memory by the art tests' own fixtures, and every name is
invented. Importers put `src/` and the art tests' folder on `sys.path` first.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from collections.abc import Mapping
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [
    str(_HERE.parent / "src"),
    str(_HERE.parents[1] / "art" / "tests"),
]

import tas_located  # noqa: E402, F401 - puts the art, sweep, and album modules on sys.path
import art_fixtures as af  # noqa: E402 - needs `ta_types` on the path from tas_located
from mutagen.id3 import ID3  # noqa: E402 - on sys.path through tas_located

#: A cover the default minimum accepts in these tests (rules use `min_px = 16`).
SMALL_PX = 32


def dirty_album(library: Path, artist: str, album: str) -> Path:
    """An album whose PNG cover carries a text chunk and has no sidecar: apply fixes it."""
    folder = library / artist / album
    af.write_mp3_with_pictures(
        folder / "01.mp3",
        [(3, "image/png", af.png_bytes(SMALL_PX, SMALL_PX, text="note"), "")],
        frames={"TPE2": artist, "TALB": album},
    )
    return folder


def clean_album(library: Path, artist: str, album: str) -> Path:
    """An album with a metadata-free JPEG cover and the matching sidecar: nothing to fix."""
    folder = library / artist / album
    cover = af.jpeg_bytes(SMALL_PX, SMALL_PX)
    af.write_mp3_with_pictures(
        folder / "01.mp3",
        [(3, "image/jpeg", cover, "")],
        frames={"TPE2": artist, "TALB": album},
    )
    (folder / "folder.jpg").write_bytes(cover)
    return folder


def bare_album(library: Path, artist: str, album: str) -> Path:
    """An album whose only track has no picture at all: `find` would search for one."""
    folder = library / artist / album
    af.write_mp3_with_pictures(
        folder / "01.mp3", [], frames={"TPE2": artist, "TALB": album}
    )
    return folder


def snapshot(root: Path) -> Mapping[str, bytes]:
    """Every file under *root* and its bytes, to prove a read-only call changed nothing."""
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def track_ids(path: Path) -> list[str]:
    """The ID3 frame keys of *path*, for asserting a picture is or is not embedded."""
    return sorted(ID3(path).keys())


class LibraryCase(unittest.TestCase):
    """A temporary library root and a redirected state, config, and home (ruling P8)."""

    def setUp(self) -> None:
        """Make the temporary root, the library folder, and the redirected environment."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.library = self.root / "Music"
        self.library.mkdir()
        self.env = {
            "HOME": str(self.root),
            "XDG_CONFIG_HOME": str(self.root / "cfg"),
            "XDG_STATE_HOME": str(self.root / "state"),
        }
