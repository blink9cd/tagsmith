"""Unit tests for the sweep's list of albums reached through a link (`linked_albums`)."""

from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

_SWEEP_SRC = str(Path(__file__).resolve().parents[1] / "src")
if _SWEEP_SRC not in sys.path:
    sys.path.insert(0, _SWEEP_SRC)

import ts_sweep_links  # noqa: E402 - follows sys.path bootstrap


def _symlink_or_skip(
    case: unittest.TestCase,
    link: Path,
    target: Path | str,
    *,
    target_is_directory: bool = False,
) -> None:
    """Create a symlink or skip the test on unprivileged Windows (WinError 1314)."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            case.skipTest("symlinks require privilege on Windows")
        raise


class LinkedAlbumsTest(unittest.TestCase):
    """Which albums are listed, and what an unreachable folder costs."""

    def test_linked_albums_ignores_hidden_files_unreadable_artist_and_catches_linked_artist(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            library = root / "library"
            outside_artist = root / "outside_artist"
            (outside_artist / "RemoteAlbum").mkdir(parents=True)
            (library / ".hidden_artist" / "HiddenAlbum").mkdir(parents=True)
            (library / "readme.txt").write_bytes(b"note")
            artist = library / "Artist"
            (artist / "RealAlbum").mkdir(parents=True)
            (artist / ".hidden_album").mkdir(parents=True)
            (artist / "cover.jpg").write_bytes(b"img")
            locked = library / "LockedArtist"
            locked.mkdir(parents=True)
            try:
                os.symlink(
                    outside_artist,
                    library / "LinkedArtist",
                    target_is_directory=True,
                )
            except OSError:  # pragma: no cover - symlink privilege absent on Windows
                self.skipTest("symlinks not supported in this environment")

            real_iterdir = Path.iterdir

            def _iterdir(path: Path) -> object:
                if path == locked:
                    raise PermissionError("unreadable")
                return real_iterdir(path)

            with mock.patch.object(Path, "iterdir", _iterdir):
                found = ts_sweep_links.linked_albums(library)
            self.assertEqual(found, ["LinkedArtist/RemoteAlbum"])

    def test_linked_albums_passes_over_a_folder_that_cannot_be_reached(self) -> None:
        """Before Python 3.14 `Path.is_dir` raises there, which ended the whole sweep."""
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            (library / "Artist" / "Album").mkdir(parents=True)
            with mock.patch.object(Path, "is_dir", side_effect=PermissionError):
                self.assertEqual(ts_sweep_links.linked_albums(library), [])

    def test_linked_albums_reports_only_a_linked_artist_it_cannot_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            library = Path(tmp) / "library"
            (library / "Real").mkdir(parents=True)
            outside = Path(tmp) / "outside"
            outside.mkdir()
            try:
                os.symlink(outside, library / "Linked", target_is_directory=True)
            except OSError:  # pragma: no cover - symlink privilege absent on Windows
                self.skipTest("symlinks not supported in this environment")

            real_iterdir = Path.iterdir

            def _iterdir(path: Path) -> object:
                if path != library:
                    raise PermissionError("unreadable")
                return real_iterdir(path)

            skipped: list[str] = []
            with mock.patch.object(Path, "iterdir", _iterdir):
                found = ts_sweep_links.linked_albums(library, skipped.append)
            # `album_dirs` has already reported the real one.
            self.assertEqual((found, skipped), ([], ["Linked"]))


class AlbumsAndLinksTest(unittest.TestCase):
    """The walk that keeps the linked albums among the real ones."""

    def setUp(self) -> None:
        """An empty library beside room for what its links lead to."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.library = self.root / "library"
        self.library.mkdir()

    def _names(self) -> list[str]:
        """The walk's albums as ``Artist/Album`` names."""
        return [
            path.relative_to(self.library).as_posix()
            for path in ts_sweep_links.albums_and_links(self.library)
        ]

    def test_linked_artists_and_albums_take_their_place_in_library_order(self) -> None:
        (self.library / "Band" / "A").mkdir(parents=True)
        (self.library / "Band" / "C").mkdir()
        outside = self.root / "Elsewhere"
        (outside / "Z").mkdir(parents=True)
        _symlink_or_skip(self, self.library / "Band" / "B", outside / "Z")
        _symlink_or_skip(self, self.library / "Aaa", outside)
        self.assertEqual(self._names(), ["Aaa/Z", "Band/A", "Band/B", "Band/C"])

    def test_an_artist_folder_that_cannot_be_listed_is_reported_once(self) -> None:
        (self.library / "Band" / "A").mkdir(parents=True)
        outside = self.root / "Elsewhere"
        for locked in (outside, self.library / "Locked"):
            locked.mkdir()
        _symlink_or_skip(
            self, self.library / "Linked", outside, target_is_directory=True
        )
        real_iterdir = Path.iterdir

        def refuse(path: Path) -> object:
            if path.name in ("Linked", "Locked"):
                raise PermissionError(13, "Permission denied", str(path))
            return real_iterdir(path)

        skipped: list[str] = []
        with mock.patch.object(Path, "iterdir", refuse):
            found = ts_sweep_links.albums_and_links(self.library, skipped.append)
        self.assertEqual(found, [self.library / "Band" / "A"])
        self.assertEqual(sorted(skipped), ["Linked", "Locked"])

    def test_unreadable_junction_artist_is_reported_skipped(self) -> None:
        junction = self.library / "JunctionArtist"
        junction.mkdir()
        real_iterdir = Path.iterdir
        real_lstat = ts_sweep_links.ak_run_folders.lstat

        def refuse(path: Path) -> Iterator[Path]:
            if path == junction:
                raise PermissionError("blocked")
            return real_iterdir(path)

        def fake_lstat(path: os.PathLike[str] | str) -> object:
            if Path(path) == junction:
                return types.SimpleNamespace(
                    st_mode=0o040755, st_reparse_tag=0xA0000003
                )
            return real_lstat(path)

        skipped: list[str] = []
        with (
            mock.patch.object(Path, "iterdir", refuse),
            mock.patch.object(ts_sweep_links.ak_run_folders, "lstat", fake_lstat),
        ):
            dropped = ts_sweep_links.linked_albums(self.library, skipped.append)
        self.assertEqual(dropped, [])
        self.assertEqual(skipped, ["JunctionArtist"])


if __name__ == "__main__":
    unittest.main()
