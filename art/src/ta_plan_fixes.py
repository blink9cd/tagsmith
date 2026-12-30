"""The pieces `ta_plan` shares: the lossless strip as a note, and the no-cover fixes.

With no cover named, `apply` runs only the fixes that leave a picture as it is (strip
its metadata, drop extra images, write a missing sidecar), track by track; a sidecar
that matched the cover a strip changes is rewritten to match it again. A strip that
cannot run (no `jpegtran`, a refused or unreadable picture) is never fatal: the picture
is kept as it is and the reason is a note, so the rest of the album carries on.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ta_image
import ta_sidecar
import ta_strip
from ta_embed import NewPicture, TrackArtWrite
from ta_rules import ArtRules, FixCategory
from ta_scan import AlbumScan, ArtCheck, unusable_sidecar_note
from ta_sidecar import SidecarWrite
from ta_types import (
    EXTENSIONS,
    ArtError,
    Picture,
    RunTool,
    TrackArt,
    Which,
)

#: The words a note carries when a strip could not run; the art sweep looks for them.
STRIP_SKIPPED: Final = "strip skipped"
#: The recorded change of a track whose cover lost only its metadata.
METADATA_STRIPPED: Final = "metadata stripped"


@dataclass(frozen=True)
class Fixes:
    """What the no-cover fixes plan: track writes, a sidecar, and notes."""

    writes: tuple[TrackArtWrite, ...]
    sidecar: SidecarWrite | None
    notes: tuple[str, ...]


def as_tuples(
    pictures: tuple[Picture, ...] | tuple[NewPicture, ...],
) -> list[tuple[int, str, str, bytes]]:
    """Pictures in the comparable form `ta_embed.read_pictures` returns."""
    return [(p.picture_type, p.mime, p.description, p.data) for p in pictures]


def write_if_changed(
    track: TrackArt, pictures: tuple[NewPicture, ...], changes: tuple[str, ...]
) -> list[TrackArtWrite]:
    """One write for *track*, or none when its pictures would not change."""
    if as_tuples(track.pictures) == as_tuples(pictures):
        return []
    return [TrackArtWrite(track.rel_path, pictures, changes)]


def new_picture(picture: Picture, data: bytes | None = None) -> NewPicture:
    """*picture* as a `NewPicture`, optionally with other bytes."""
    return NewPicture(
        picture.mime,
        picture.data if data is None else data,
        picture.picture_type,
        picture.description,
    )


def strip_or_keep(
    data: bytes, label: str, notes: list[str], run: RunTool, which: Which
) -> bytes:
    """*data* stripped losslessly when it carries metadata; kept, noted, if it cannot be.

    Every way the strip can fail to run is a skip: no `jpegtran`, a refusal (a changed
    pixel, an orientation that would be lost), a picture that is not a readable JPEG or
    PNG. *label* names the picture in the note.
    """
    return Stripper(run, which).strip_or_keep(data, label, notes)


@dataclass
class Stripper:
    """`strip_or_keep` over one album, each distinct picture stripped once.

    An album's tracks usually carry one cover, and a strip decodes it twice to prove no
    pixel moved, which on a large cover took most of a whole run when done per track.
    """

    run: RunTool
    which: Which
    #: Each picture's bytes to its stripped bytes, and why it was kept (None if it was not).
    _done: dict[bytes, tuple[bytes, str | None]] = field(default_factory=dict)

    def strip_or_keep(self, data: bytes, label: str, notes: list[str]) -> bytes:
        """As the function of that name; a skip is noted under every *label*."""
        if data not in self._done:
            self._done[data] = self._strip(data)
        stripped, skipped = self._done[data]
        if skipped is not None:
            notes.append(f"{label}: {STRIP_SKIPPED}: {skipped}")
        return stripped

    def _strip(self, data: bytes) -> tuple[bytes, str | None]:
        """*data* stripped, or as it is with the reason it could not be."""
        try:
            info = ta_image.probe(data)
            if not info.has_metadata:
                return data, None
            return (
                ta_strip.strip_picture(
                    data, info.format, run=self.run, which=self.which
                ),
                None,
            )
        except ArtError as error:
            return data, str(error)


def _keep_front_only(track: TrackArt) -> tuple[Picture, ...]:
    """The track's first front cover alone, or all its pictures when it has none."""
    front = next((p for p in track.pictures if p.is_front_cover), None)
    return track.pictures if front is None else (front,)


def _changes(
    track: TrackArt, kept: tuple[Picture, ...], pictures: tuple[NewPicture, ...]
) -> tuple[str, ...]:
    """Words for what a per-track fix changed.

    *pictures* were made from *kept* one for one, so each is compared with its own
    source, never with the track's picture in the same position.
    """
    words: list[str] = []
    if len(pictures) < len(track.pictures):
        words.append(f"removed {len(track.pictures) - len(pictures)} extra picture(s)")
    if any(n.data != o.data for n, o in zip(pictures, kept, strict=True)):
        words.append(METADATA_STRIPPED)
    return tuple(words)


def _track_writes(
    scan: AlbumScan, rules: ArtRules, notes: list[str], stripper: Stripper
) -> list[TrackArtWrite]:
    """The per-track strip and extra-image removal `[art].fix` enables."""
    writes: list[TrackArtWrite] = []
    strip = FixCategory.STRIP_METADATA in rules.fix
    only_front = FixCategory.REMOVE_EXTRA_IMAGES in rules.fix
    for track in scan.art.tracks:
        if track.error is not None or not track.pictures:
            continue
        kept = _keep_front_only(track) if only_front else track.pictures
        pictures = tuple(
            new_picture(
                p,
                stripper.strip_or_keep(p.data, f"{track.rel_path} picture {n}", notes)
                if strip
                else None,
            )
            for n, p in enumerate(kept, 1)
        )
        writes += write_if_changed(track, pictures, _changes(track, kept, pictures))
    return writes


def _following_sidecar(
    scan: AlbumScan, rules: ArtRules, stripper: Stripper
) -> SidecarWrite | None:
    """The rewrite of a sidecar that matched the cover the strip is about to change."""
    assert scan.cover is not None  # the caller checked
    if FixCategory.STRIP_METADATA not in rules.fix:
        return None
    # The tracks' strips already note a skip; this one would only repeat it.
    after = stripper.strip_or_keep(scan.cover.data, "the sidecar", [])
    return ta_sidecar.follow_cover(scan.art.sidecars, scan.cover.data, after)


def _missing_sidecar(
    scan: AlbumScan, rules: ArtRules, notes: list[str], stripper: Stripper
) -> SidecarWrite | None:
    """The sidecar `write_sidecar` adds when none exists, or the one a strip rewrites.

    A sidecar that differs is noted and left; one that matched the cover follows its
    strip (`ta_sidecar.follow_cover`).
    """
    notes += [
        f"{f.detail}: left as is; name a cover to replace it"
        for f in scan.findings
        if f.check is ArtCheck.SIDECAR_DIFFERS
    ]
    unusable = scan.art.unusable_sidecars
    if unusable:
        notes.append(unusable_sidecar_note(unusable))
    if scan.cover is None or scan.info is None or unusable:
        return None
    if scan.art.sidecars:
        return _following_sidecar(scan, rules, stripper)
    if FixCategory.WRITE_SIDECAR not in rules.fix:
        return None
    data = scan.cover.data
    if FixCategory.STRIP_METADATA in rules.fix:
        data = stripper.strip_or_keep(data, "the sidecar", notes)
    name = f"{rules.sidecar_name}{EXTENSIONS[scan.info.format]}"
    return SidecarWrite(name, data)


def unchanged_fixes(
    scan: AlbumScan, rules: ArtRules, run: RunTool, which: Which
) -> Fixes:
    """The plan when no cover is named: per-track fixes and a missing sidecar."""
    notes: list[str] = []
    stripper = Stripper(run, which)
    writes = _track_writes(scan, rules, notes, stripper)
    sidecar = _missing_sidecar(scan, rules, notes, stripper)
    return Fixes(tuple(writes), sidecar, tuple(dict.fromkeys(notes)))
