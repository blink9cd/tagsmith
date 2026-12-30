"""What `apply` will write, decided before anything is locked or written.

Encodes the table in the plan: with no cover named, only the picture-unchanged fixes
in `[art].fix` run, track by track; naming a cover (`--cover`, `--square`, `--shrink`;
`--cover common` names the cover most tracks already share)
puts one chosen image on every track and writes the sidecar, and every other embedded
picture goes (entry 2: a downloaded cover replaces whatever is there). A plan that
cannot be carried out carries a `refusal` and, for a big mismatch, the two crop
previews. A sidecar name the album holds as a link or unreadable file is never written
over: a named cover refuses, the no-cover fixes skip the sidecar and say why.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_files
import ak_run_folders
import ta_image
import ta_layout
import ta_proposal
import ta_shrink
import ta_square
from ta_embed import NewPicture, TrackArtWrite
from ta_plan_fixes import strip_or_keep, unchanged_fixes, write_if_changed
from ta_proposal import Proposal
from ta_rules import ArtRules
from ta_scan import AlbumScan, unusable_sidecar_note
from ta_sidecar import SidecarWrite
from ta_types import (
    EXTENSIONS,
    FRONT_COVER,
    IMAGE_LIMIT_BYTES,
    MIME_TYPES,
    ArtError,
    CropKind,
    ImageInfo,
    RunTool,
    Which,
)

CANDIDATE: Final = "candidate"
COMMON: Final = "common"
PREVIEW: Final = "preview"
TRACK_PREFIX: Final = "track:"
_PREVIEW_SOURCE_STEM: Final = "source"
_PREVIEW_SOURCE_NAMES: Final = tuple(
    f"{_PREVIEW_SOURCE_STEM}{ext}" for ext in EXTENSIONS.values()
)
#: The progress lines of an apply's two stages before its first track.
CHECKING: Final = "Checking the cover"
PREPARING: Final = "Preparing the cover"
STAGES: Final = (CHECKING, PREPARING)
_CROP_STEMS: Final = {
    CropKind.CENTER: "proposal-center",
    CropKind.SPLIT: "proposal-split",
}


@dataclass(frozen=True)
class ApplyOptions:
    """The picture choices named on the command line."""

    cover: str | None = None
    crop: CropKind | None = None
    square: bool = False
    shrink: bool = False

    @property
    def names_a_cover(self) -> bool:
        """True when the owner asked for a cover to be chosen or reworked."""
        return self.cover is not None or self.square or self.shrink


@dataclass(frozen=True)
class ApplyPlan:
    """Each track's new pictures, the sidecar to write, and what to tell the owner."""

    album: Path
    writes: tuple[TrackArtWrite, ...]
    sidecar: SidecarWrite | None
    notes: tuple[str, ...]
    refusal: str | None = None
    previews: Mapping[str, bytes] = field(default_factory=lambda: MappingProxyType({}))
    preview_source: tuple[str, bytes] | None = None

    @property
    def needs_change(self) -> bool:
        """True when anything would be written."""
        return self.refusal is None and (bool(self.writes) or self.sidecar is not None)

    @property
    def preview_files(self) -> dict[str, bytes]:
        """All files to write into `.previews/`: crop previews plus any saved source."""
        files = dict(self.previews)
        if self.preview_source is not None:
            name, data = self.preview_source
            files[name] = data
        return files


@dataclass(frozen=True)
class _Cover:
    """The chosen image before it is reworked, and where it came from."""

    data: bytes
    info: ImageInfo
    origin: str


def _is_file_cover(cover: str | None) -> bool:
    """True when *cover* names a local image file rather than a keyword or track."""
    return (
        cover is not None
        and cover not in (CANDIDATE, COMMON, PREVIEW)
        and not cover.startswith(TRACK_PREFIX)
    )


def _read_file_cover(text: str) -> bytes:
    """The bytes of the image file *text* names; `ArtError` naming it if unreadable."""
    try:
        return ak_files.read_regular(Path(text).expanduser(), IMAGE_LIMIT_BYTES + 1)
    except OSError as error:
        raise ArtError(f"cannot read {text}: {type(error).__name__}") from None


def _read_preview_source(album: Path) -> bytes:
    """Read `.previews/source.{jpg,png}` safely; `ArtError` if missing, linked, or bad."""
    folder = ta_layout.previews_dir(album)
    for candidate in (folder.parent, folder):
        if ak_run_folders.is_link_or_junction(candidate):
            raise ArtError(
                f"{candidate.name} is a link; refusing to read outside the album"
            )
    for name in _PREVIEW_SOURCE_NAMES:
        try:
            return ak_files.read_regular(
                folder / name, IMAGE_LIMIT_BYTES + 1, follow=False
            )
        except FileNotFoundError:
            continue
        except OSError as error:
            raise ArtError(
                f"cannot read preview {name}: {type(error).__name__}"
            ) from None
    raise ArtError("no saved preview cover: choose a cover image first")


def _pick_proposal(
    proposal: tuple[Proposal, Mapping[str, bytes]] | None, crop: CropKind | None
) -> bytes:
    """The proposal image to apply: the one image, or center (default) or split."""
    if proposal is None:
        raise ArtError("no proposal: run --mode find first")
    record, images = proposal
    if record.crop not in _CROP_STEMS:
        first = next(iter(images.values()), None)
        if first is None:
            raise ArtError("the proposal has no image: run --mode find again")
        return first
    stem = _CROP_STEMS[crop or CropKind.CENTER]
    for name, data in images.items():
        if Path(name).stem == stem:
            return data
    raise ArtError(f"the proposal has no {stem} image: run --mode find again")


def _track_cover(scan: AlbumScan, name: str) -> bytes:
    """The front cover of track *name*, or `ArtError` when it has none."""
    track = next((t for t in scan.art.tracks if t.rel_path == name), None)
    front = None if track is None else next(iter(track.front_covers), None)
    if front is None:
        raise ArtError(f"no track {name} with a front cover")
    return front.data


def _shared_cover(scan: AlbumScan) -> bytes:
    """The front cover most tracks carry (`--cover common`), or `ArtError` if none does."""
    if scan.cover is None:
        raise ArtError("no shared cover: no track carries a front cover")
    return scan.cover.data


def _named_source(
    scan: AlbumScan,
    options: ApplyOptions,
    proposal: tuple[Proposal, Mapping[str, bytes]] | None,
) -> _Cover:
    """Resolve `--cover` (or the common cover for a bare --square/--shrink) to bytes."""
    cover = options.cover
    if cover == CANDIDATE:
        data, origin = _pick_proposal(proposal, options.crop), "the proposal"
    elif cover == COMMON:
        data, origin = _shared_cover(scan), "the shared cover"
    elif cover == PREVIEW:
        data, origin = _read_preview_source(scan.art.album), "the saved preview cover"
    elif cover is not None and cover.startswith(TRACK_PREFIX):
        name = cover.removeprefix(TRACK_PREFIX)
        data, origin = _track_cover(scan, name), name
    elif cover is not None:
        data, origin = _read_file_cover(cover), cover
    elif scan.cover is not None:
        data, origin = scan.cover.data, "the current cover"
    else:
        raise ArtError("no cover to rework: name one with --cover")
    return _Cover(data, ta_image.probe(data), origin)


def _previews(chosen: _Cover, rules: ArtRules) -> dict[str, bytes]:
    """The center-crop and split renderings of a big mismatch, by proposal file name."""
    info = chosen.info
    previews: dict[str, bytes] = {}
    for crop in (CropKind.CENTER, CropKind.SPLIT):
        plan = ta_square.plan_square(info.width, info.height, rules.ask_ratio, crop)
        name = ta_proposal.image_name(crop, info.format)
        previews[name] = ta_image.render_square(chosen.data, plan, info.format)
    return previews


def _squared(
    chosen: _Cover, rules: ArtRules, options: ApplyOptions
) -> tuple[bytes, dict[str, bytes]]:
    """The cover made square as asked; previews for an undecided big mismatch.

    A cover that is not square is refused unless `--square` is given, except the
    common cover, whether named (`--cover common`) or reworked by `--shrink` alone:
    it is already the album's cover, so its shape is kept unless `--square` asks.
    """
    info = chosen.info
    keeps_shape = options.cover in (None, COMMON) and not options.square
    if info.is_square or keeps_shape:
        return chosen.data, {}
    auto_square = _is_file_cover(options.cover) or options.cover == PREVIEW
    if not options.square and not auto_square:
        raise ArtError(
            f"{chosen.origin} is {info.width} by {info.height}; add --square"
        )
    plan = ta_square.plan_square(info.width, info.height, rules.ask_ratio, options.crop)
    if plan.big_mismatch and options.crop is None:
        return b"", _previews(chosen, rules)
    return ta_image.render_square(chosen.data, plan, info.format), {}


def _within_limits(
    data: bytes, rules: ArtRules, options: ApplyOptions, notes: list[str]
) -> bytes:
    """*data* shrunk when it is over a limit and `--shrink` is on; else noted."""
    info = ta_image.probe(data)
    if info.long_side <= rules.max_px and info.byte_size <= rules.max_bytes:
        return data
    if not options.shrink:
        notes.append("over the size limit; add --shrink to shrink it")
        return data
    shrunk = ta_shrink.shrink_cover(data, info, rules)
    if shrunk is None:
        raise ArtError(
            f"cannot get under {rules.max_bytes} bytes without going under "
            f"{rules.min_px} px: the minimum stops it"
        )
    return shrunk


def _sidecar_for(
    scan: AlbumScan, rules: ArtRules, final: bytes, info: ImageInfo, notes: list[str]
) -> SidecarWrite | None:
    """The sidecar a named cover writes, or None when it already holds *final* alone.

    Raises `ArtError` when the album holds a link or unreadable file under the target
    name (compared without regard to letter case): it is never replaced or followed.
    """
    name = f"{rules.sidecar_name}{EXTENSIONS[info.format]}"
    unusable = scan.art.unusable_sidecars
    if any(n.casefold() == name.casefold() for n in unusable):
        raise ArtError(
            f"cannot write {name}: the album has a link or unreadable file of that "
            f"name ({', '.join(unusable)}); move it aside first"
        )
    if unusable:
        notes.append(unusable_sidecar_note(unusable))
    held = scan.art.sidecars
    if (
        len(held) == 1
        and held[0].name.casefold() == name.casefold()
        and held[0].data == final
    ):
        return None
    return SidecarWrite(name, final)


def _cover_writes(
    scan: AlbumScan, front: NewPicture, notes: list[str]
) -> list[TrackArtWrite]:
    """Every readable track gets *front* alone; unreadable ones are noted, skipped."""
    writes: list[TrackArtWrite] = []
    for track in scan.art.tracks:
        if track.error is not None:
            notes.append(f"{track.rel_path}: cannot be read; left alone")
            continue
        had = bool(track.front_covers)
        words = ("cover replaced",) if had else ("cover added",)
        writes += write_if_changed(track, (front,), words)
    return writes


def _named_plan(
    scan: AlbumScan,
    rules: ArtRules,
    options: ApplyOptions,
    data: bytes,
    run: RunTool,
    which: Which,
) -> ApplyPlan:
    """Finish the named path: limits, strip, one front cover per track, the sidecar."""
    notes: list[str] = []
    album = scan.art.album
    try:
        sized = _within_limits(data, rules, options, notes)
        final = strip_or_keep(sized, "the cover", notes, run, which)
        info = ta_image.probe(final)
        front = NewPicture(MIME_TYPES[info.format], final, FRONT_COVER, "")
        sidecar = _sidecar_for(scan, rules, final, info, notes)
    except ArtError as error:
        return ApplyPlan(album, (), None, (), refusal=str(error))
    writes = _cover_writes(scan, front, notes)
    return ApplyPlan(album, tuple(writes), sidecar, tuple(dict.fromkeys(notes)))


def plan_apply(
    scan: AlbumScan,
    rules: ArtRules,
    options: ApplyOptions,
    *,
    proposal: tuple[Proposal, Mapping[str, bytes]] | None,
    run: RunTool,
    which: Which,
) -> ApplyPlan:
    """Decide what `apply` writes for *scan* under *rules* and *options*."""
    album = scan.art.album
    if not options.names_a_cover:
        fixes = unchanged_fixes(scan, rules, run, which)
        return ApplyPlan(album, fixes.writes, fixes.sidecar, fixes.notes)
    try:
        chosen = _named_source(scan, options, proposal)
        data, previews = _squared(chosen, rules, options)
    except ArtError as error:
        return ApplyPlan(album, (), None, (), refusal=str(error))
    if previews:
        names = " and ".join(sorted(previews))
        refusal = f"big mismatch: look at {names}, then rerun with --crop center or --crop split"
        source = (
            (f"{_PREVIEW_SOURCE_STEM}{EXTENSIONS[chosen.info.format]}", chosen.data)
            if _is_file_cover(options.cover) or options.cover == PREVIEW
            else None
        )
        return ApplyPlan(
            album,
            (),
            None,
            (),
            refusal=refusal,
            previews=MappingProxyType(previews),
            preview_source=source,
        )
    return _named_plan(scan, rules, options, data, run, which)
