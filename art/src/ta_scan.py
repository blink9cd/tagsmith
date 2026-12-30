"""`scan`'s art checks: what is wrong with an album's cover, in the owner's terms.

The album's cover is the front cover most tracks share (ties go to the earliest
track). Each finding carries a sentence for the report. `needs_find` is true when
there is no usable cover to fix: none at all, or one under the minimum. Pure: the
caller reads the album, this only judges it.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ta_image
import ta_square
from ta_rules import ArtRules
from ta_types import (
    AlbumArt,
    ImageInfo,
    ImageRefusedError,
    Picture,
    SquarePlan,
    TrackArt,
)

#: What an unusable sidecar is, in the words both scan's finding and apply's note use.
UNUSABLE_SIDECAR_WORDS: Final = "a link, an unreadable file, or an oversized file"


def unusable_sidecar_note(names: tuple[str, ...]) -> str:
    """The note saying which sidecars apply leaves alone, and why."""
    return f"{', '.join(names)}: {UNUSABLE_SIDECAR_WORDS}; left alone"


class ArtCheck(StrEnum):
    """One kind of finding."""

    UNREADABLE = "unreadable"
    MISSING = "missing"
    NOT_FRONT_COVER = "not_front_cover"
    SEVERAL_IMAGES = "several_images"
    TRACKS_DIFFER = "tracks_differ"
    UNDER_MIN = "under_min"
    NOT_SQUARE = "not_square"
    HAS_METADATA = "has_metadata"
    OVER_LIMIT = "over_limit"
    SIDECAR_MISSING = "sidecar_missing"
    SIDECAR_DIFFERS = "sidecar_differs"
    SIDECAR_UNUSABLE = "sidecar_unusable"


@dataclass(frozen=True)
class Finding:
    """One check that failed, with the sentence the report prints."""

    check: ArtCheck
    detail: str


@dataclass(frozen=True)
class AlbumScan:
    """An album's art, its findings, and its measured cover."""

    art: AlbumArt
    findings: tuple[Finding, ...]
    cover: Picture | None
    info: ImageInfo | None
    square: SquarePlan | None

    def has(self, check: ArtCheck) -> bool:
        """True when *check* was found."""
        return any(f.check is check for f in self.findings)

    @property
    def needs_find(self) -> bool:
        """True when `find` should look for a cover: no front cover, or too small.

        An album whose every track is unreadable is not offered: nothing could be
        written to it.
        """
        if all(t.error is not None for t in self.art.tracks):
            return False
        return self.cover is None or self.has(ArtCheck.UNDER_MIN)


def common_cover(art: AlbumArt) -> Picture | None:
    """The front cover most tracks carry, the earliest track's on a tie.

    A track's lone picture typed Other counts as its front cover (`front_covers`).
    """
    fronts = [p for t in art.tracks for p in t.front_covers]
    if not fronts:
        return None
    counts = Counter(p.sha256 for p in fronts)
    best = max(counts.values())
    return next(p for p in fronts if counts[p.sha256] == best)


def _names(tracks: list[TrackArt]) -> str:
    """The tracks' album-relative names, comma-separated."""
    return ", ".join(t.rel_path for t in tracks)


def _front_hash(track: TrackArt) -> str | None:
    """The hash of the track's first front cover (or lone Other picture), or None."""
    return next((p.sha256 for p in track.front_covers), None)


def _picture_findings(readable: list[TrackArt]) -> list[Finding]:
    """Findings about how many pictures the tracks hold and of what kind."""
    found: list[Finding] = []
    bare = [t for t in readable if not t.pictures]
    if bare:
        found.append(Finding(ArtCheck.MISSING, f"no picture: {_names(bare)}"))
    several = [t for t in readable if len(t.pictures) > 1]
    if several:
        found.append(
            Finding(ArtCheck.SEVERAL_IMAGES, f"more than one: {_names(several)}")
        )
    no_front = [t for t in readable if t.pictures and _front_hash(t) is None]
    if no_front:
        found.append(
            Finding(ArtCheck.NOT_FRONT_COVER, f"no front cover: {_names(no_front)}")
        )
    return found


def _track_findings(art: AlbumArt) -> list[Finding]:
    """Findings about the tracks as a set."""
    found: list[Finding] = []
    errors = [t for t in art.tracks if t.error is not None]
    if errors:
        found.append(Finding(ArtCheck.UNREADABLE, f"cannot read: {_names(errors)}"))
    readable = [t for t in art.tracks if t.error is None]
    found += _picture_findings(readable)
    if len({_front_hash(t) for t in readable}) > 1:
        found.append(
            Finding(ArtCheck.TRACKS_DIFFER, "the tracks do not all carry one cover")
        )
    return found


def _cover_findings(
    info: ImageInfo, plan: SquarePlan, rules: ArtRules
) -> list[Finding]:
    """Findings about the cover image itself."""
    found: list[Finding] = []
    size = f"{info.width} by {info.height}"
    if info.short_side < rules.min_px:
        found.append(
            Finding(ArtCheck.UNDER_MIN, f"{size} is under the {rules.min_px} minimum")
        )
    if not info.is_square:
        found.append(Finding(ArtCheck.NOT_SQUARE, ta_square.describe(plan)))
    if info.has_metadata:
        found.append(Finding(ArtCheck.HAS_METADATA, "the cover carries metadata"))
    if info.long_side > rules.max_px or info.byte_size > rules.max_bytes:
        found.append(
            Finding(
                ArtCheck.OVER_LIMIT,
                f"{size}, {info.byte_size} bytes: over {rules.max_px} px"
                f" or {rules.max_bytes} bytes",
            )
        )
    return found


def _unusable_findings(art: AlbumArt) -> list[Finding]:
    """One finding per sidecar scan cannot use, whether or not the album has a cover."""
    return [
        Finding(ArtCheck.SIDECAR_UNUSABLE, f"{name}: {UNUSABLE_SIDECAR_WORDS}")
        for name in art.unusable_sidecars
    ]


def _sidecar_findings(art: AlbumArt, cover: Picture) -> list[Finding]:
    """Findings about the sidecar beside the tracks."""
    found = _unusable_findings(art)
    if not art.sidecars and not found:
        return [Finding(ArtCheck.SIDECAR_MISSING, "no sidecar image")]
    differ = [s.name for s in art.sidecars if s.data != cover.data]
    if differ:
        detail = f"differs from the cover: {', '.join(differ)}"
        found.append(Finding(ArtCheck.SIDECAR_DIFFERS, detail))
    return found


def scan_art(art: AlbumArt, rules: ArtRules) -> AlbumScan:
    """Check *art* against *rules*."""
    findings = _track_findings(art)
    cover = common_cover(art)
    if cover is None:
        findings += _unusable_findings(art)
        return AlbumScan(art, tuple(findings), None, None, None)
    try:
        info = ta_image.probe(cover.data)
    except ImageRefusedError as error:
        findings.append(Finding(ArtCheck.UNREADABLE, f"the cover: {error}"))
        findings += _unusable_findings(art)
        return AlbumScan(art, tuple(findings), cover, None, None)
    plan = ta_square.plan_square(info.width, info.height, rules.ask_ratio)
    findings += _cover_findings(info, plan, rules) + _sidecar_findings(art, cover)
    return AlbumScan(art, tuple(findings), cover, info, plan)
