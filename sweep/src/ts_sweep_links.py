"""The linked albums `library_walk.album_dirs` passes over, so every sweep can name them.

`album_dirs` passes over linked folders without a word. A sweep promises to name and
count each one it skips: `linked_albums` lists them alone, and `albums_and_links` puts
them back among the real albums, for a loop that checks each album for a link itself.
"""

from __future__ import annotations

import os
from pathlib import Path

import ts_sweep_located  # noqa: F401 - puts album and shared libraries on sys.path
import ak_run_folders
import ak_sweep_run
import library_walk


def linked_albums(
    library: Path, on_skip: library_walk.SkipReporter = library_walk.ignore_skipped
) -> list[str]:
    """``Artist/Album`` names under *library* reached through a link or outside it.

    A linked artist folder that cannot be listed goes to *on_skip* by name; a real one
    is `library_walk.album_dirs`' to report. `os.path.isdir`, unlike `Path.is_dir`
    before Python 3.14, never raises for a folder that cannot be reached.
    """
    dropped: list[str] = []
    for artist in sorted(library.iterdir()):
        if artist.name.startswith(".") or not os.path.isdir(artist):
            continue
        try:
            entries = sorted(artist.iterdir())
        except OSError:
            if ak_run_folders.is_link_or_junction(artist):
                on_skip(artist.name)
            continue
        for album in entries:
            if album.name.startswith(".") or not os.path.isdir(album):
                continue
            if ak_sweep_run.linked_now(album, library):
                dropped.append(f"{artist.name}/{album.name}")
    return dropped


def albums_and_links(
    library: Path, on_skip: library_walk.SkipReporter = library_walk.ignore_skipped
) -> list[Path]:
    """Every ``Artist/Album`` folder under *library*, linked ones too, in library order.

    The caller must skip the linked ones (`ak_sweep_run.linked_now`): a link may lead
    outside the library. An artist folder that cannot be listed goes to *on_skip* by
    name. A set deduplicates any album returned by both walks.
    """
    albums = set(library_walk.album_dirs(library, on_skip))
    albums.update(library / name for name in linked_albums(library, on_skip))
    return sorted(albums)
