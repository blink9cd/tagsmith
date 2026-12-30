"""Read-only library art scan: per-check album counts with example names.

Walks a music library with `ts_sweep_links.albums_and_links`, skips albums reached through a
link, reads each album's art with `ta_read.read_album` and judges it with
`ta_scan.scan_art`. Nothing is locked, written, or fetched, and no `.tagsmith-art/`
folder is made. An album that cannot be read is an error line; the scan goes on.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import tas_located  # noqa: F401 - puts the art and tag halves and album_kit on sys.path
import ak_sweep_run
import ta_read
import ta_scan
import ts_sweep_links
from ak_errors import AlbumKitError
from ta_rules import ArtRules
from ta_types import ArtError
from ts_errors import TagsmithError

#: Example album names kept per check.
MAX_EXAMPLES: Final = 3


@dataclass(frozen=True)
class CheckTally:
    """One check: how many albums failed it, and up to three of their names."""

    check: str
    albums: int
    examples: tuple[str, ...]


@dataclass(frozen=True)
class LibraryArtScan:
    """What a read-only scan of a library found."""

    library: Path
    rules_digest: str
    albums_scanned: int
    albums_skipped: int
    checks: tuple[CheckTally, ...]
    find_albums: tuple[str, ...]
    errors: tuple[str, ...]


@dataclass
class _Bucket:
    """A mutable per-check accumulator."""

    albums: int = 0
    examples: list[str] = field(default_factory=list)

    def add(self, name: str) -> None:
        """Count *name* once, keeping the first few names."""
        self.albums += 1
        if len(self.examples) < MAX_EXAMPLES:
            self.examples.append(name)


def _read_and_judge(album: Path, rules: ArtRules) -> ta_scan.AlbumScan:
    """The album's art and what is wrong with it."""
    return ta_scan.scan_art(ta_read.read_album(album, rules.sidecar_name), rules)


def scan_library(
    library: Path,
    rules: ArtRules,
    *,
    notice: Callable[[str], None] | None = None,
) -> LibraryArtScan:
    """Walk *library* read-only and tally each art check across its albums."""
    say = notice or (lambda _text: None)
    errors: list[str] = []
    buckets: dict[str, _Bucket] = {}
    find_albums: list[str] = []
    scanned = 0
    skipped = 0

    def _on_skip(artist: str) -> None:
        errors.append(f"skipped artist {artist}: cannot list folder")
        say(errors[-1])

    for album in ts_sweep_links.albums_and_links(library, on_skip=_on_skip):
        name = album.relative_to(library).as_posix()
        if ak_sweep_run.linked_now(album, library):
            skipped += 1
            say(
                f"skipped album {name}: reached through a link or outside the "
                "library; not scanned"
            )
            continue
        try:
            judged = _read_and_judge(album, rules)
        except (ArtError, TagsmithError, AlbumKitError, OSError) as error:
            errors.append(f"{name}: {error}")
            continue
        scanned += 1
        for check in dict.fromkeys(f.check for f in judged.findings):
            buckets.setdefault(check.value, _Bucket()).add(name)
        if judged.needs_find:
            find_albums.append(name)
    ordered = sorted(buckets.items(), key=lambda item: (-item[1].albums, item[0]))
    return LibraryArtScan(
        library=library,
        rules_digest=rules.digest,
        albums_scanned=scanned,
        albums_skipped=skipped,
        checks=tuple(
            CheckTally(key, bucket.albums, tuple(bucket.examples))
            for key, bucket in ordered
        ),
        find_albums=tuple(find_albums),
        errors=tuple(errors),
    )
