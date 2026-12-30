"""The proposal folder, `<album>/.tagsmith-art/.proposal/`: what `find` chose.

It holds the rendered cover (`proposal.jpg`, or `proposal-center.jpg` and
`proposal-split.jpg` for a big mismatch) and `proposal.json`, which records where it
came from, every other candidate `find` measured, and each image's SHA-256. A new
proposal replaces the old one whole: it is built in a hidden folder beside it and
swapped in by two renames. `apply` moves it into its run folder (`consume_proposal`),
so the run's record keeps what it applied; `accept` discards one never applied.

A `find` killed mid-write can leave a `.proposal.<hex>.build` folder; the next `find`
removes it, and until then `accept` refuses the unknown entry by name, which is the
safe direction. The `.previews/` folder beside `.proposal/` is never touched here.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_files
import ak_run_folders
import bounded_fetch
from ta_layout import PROPOSAL_DIR, proposal_dir
from ta_types import (
    EXTENSIONS,
    IMAGE_LIMIT_BYTES,
    CropKind,
    ImageFormat,
    MatchKind,
    ProposalError,
    SourceName,
    sha256_hex,
)

PROPOSAL_RECORD: Final = "proposal.json"
#: The run-folder subfolder a consumed proposal moves to.
CONSUMED_DIR: Final = "proposal"
_RECORD_LIMIT: Final = 64 * 1024
_NAMES: Final = frozenset(
    f"{stem}{ext}"
    for stem in ("proposal", "proposal-center", "proposal-split")
    for ext in EXTENSIONS.values()
)
_STEMS: Final = {CropKind.CENTER: "proposal-center", CropKind.SPLIT: "proposal-split"}


@dataclass(frozen=True)
class ProposalImage:
    """One image file in the proposal and its SHA-256."""

    name: str
    sha256: str


@dataclass(frozen=True)
class OtherCandidate:
    """A measured candidate `find` did not choose: where, how big, which edition."""

    source: SourceName
    image_url: str
    width: int
    height: int
    kind: MatchKind


@dataclass(frozen=True)
class Proposal:
    """What `find` chose and why; `source` None is the owner's own image."""

    source: SourceName | None
    artist: str
    album: str
    image_url: str
    kind: MatchKind
    width: int
    height: int
    below_min: bool
    found: str
    rules_digest: str
    crop: CropKind
    images: tuple[ProposalImage, ...]
    #: Every other candidate measured, so the owner sees what else was on offer.
    others: tuple[OtherCandidate, ...] = ()


def image_name(crop: CropKind, fmt: ImageFormat = ImageFormat.JPEG) -> str:
    """The file name of the proposal image rendered with *crop* as *fmt*."""
    return f"{_STEMS.get(crop, 'proposal')}{EXTENSIONS[fmt]}"


def _remove_stale(parent: Path) -> None:
    """Remove build and swap folders a killed `find` left beside the proposal.

    Only real folders named `.proposal.<something>` go; `.previews/`, links, and files
    are left alone.
    """
    for entry in parent.iterdir():
        if (
            entry.name.startswith(f"{PROPOSAL_DIR}.")
            and entry.is_dir()
            and not entry.is_symlink()
        ):
            shutil.rmtree(entry)


def _check_urls(proposal: Proposal) -> None:
    """Refuse a non-https image URL (defense in depth; the owner's image has none)."""
    urls = [other.image_url for other in proposal.others]
    if proposal.source is not None:
        urls.append(proposal.image_url)
    for url in urls:
        if bounded_fetch.https_url_or_none(url) is None:
            raise ProposalError("a proposal image URL is not https")


def _refuse_linked_proposal(folder: Path) -> None:
    """Raise `ProposalError` if *folder* or its parent is a symlink or junction."""
    for candidate in (folder.parent, folder):
        if ak_run_folders.is_link_or_junction(candidate):
            raise ProposalError(f"refusing symlinked proposal path: {candidate}")


def write_proposal(
    album: Path, proposal: Proposal, images: Mapping[str, bytes]
) -> Path:
    """Replace the album's proposal with *proposal* and *images*; return its folder."""
    _check_urls(proposal)
    target = proposal_dir(album)
    _refuse_linked_proposal(target)
    if target.exists() and not target.is_dir():
        raise ProposalError(f"proposal path is not a directory: {target}")
    parent = target.parent
    parent.mkdir(exist_ok=True)
    _remove_stale(parent)
    build = parent / f"{PROPOSAL_DIR}.{uuid.uuid4().hex}.build"
    build.mkdir()
    recorded = tuple(
        ProposalImage(name, sha256_hex(data)) for name, data in sorted(images.items())
    )
    for name, data in images.items():
        ak_files.write_confirmed(build / name, data)
    doc = dataclasses.asdict(dataclasses.replace(proposal, images=recorded))
    record = json.dumps(doc, indent=2).encode()
    ak_files.write_confirmed(build / PROPOSAL_RECORD, record)
    old = parent / f"{PROPOSAL_DIR}.{uuid.uuid4().hex}.old"
    if target.exists():
        os.replace(target, old)
    os.replace(build, target)
    ak_files.sync_folder(parent)
    if old.exists():
        shutil.rmtree(old)
    return target


def _parse(data: bytes) -> Proposal:
    """`proposal.json` as a `Proposal`; `ProposalError` when malformed."""
    try:
        raw = json.loads(data)
        images = tuple(ProposalImage(**item) for item in raw.pop("images"))
        others = tuple(
            OtherCandidate(
                **{
                    **item,
                    "source": SourceName(item["source"]),
                    "kind": MatchKind(item["kind"]),
                }
            )
            for item in raw.pop("others")
        )
        source = None if raw["source"] is None else SourceName(raw["source"])
        parsed = Proposal(
            **{
                **raw,
                "source": source,
                "kind": MatchKind(raw["kind"]),
                "crop": CropKind(raw["crop"]),
                "images": images,
                "others": others,
            }
        )
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise ProposalError(
            f"{PROPOSAL_RECORD} is malformed: {type(error).__name__}"
        ) from None
    if not parsed.images:
        raise ProposalError(f"{PROPOSAL_RECORD} has no images")
    return parsed


def read_proposal(album: Path) -> tuple[Proposal, Mapping[str, bytes]] | None:
    """The album's proposal and its images, each hash-checked; None if absent."""
    folder = proposal_dir(album)
    _refuse_linked_proposal(folder)
    try:
        record = ak_files.read_regular(
            folder / PROPOSAL_RECORD, _RECORD_LIMIT, follow=False
        )
    except FileNotFoundError:
        return None
    proposal = _parse(record)
    images: dict[str, bytes] = {}
    for image in proposal.images:
        if image.name not in _NAMES:
            raise ProposalError(f"{PROPOSAL_RECORD} names an unknown file")
        try:
            data = ak_files.read_regular(
                folder / image.name, IMAGE_LIMIT_BYTES + 1, follow=False
            )
        except FileNotFoundError:
            raise ProposalError(f"{image.name} is missing; run find again") from None
        if sha256_hex(data) != image.sha256:
            raise ProposalError(
                f"{image.name} changed since find wrote it; run find again"
            )
        images[image.name] = data
    return proposal, images


def consume_proposal(album: Path, run_dir: Path) -> bool:
    """Move the proposal into *run_dir*; False when there is none."""
    folder = proposal_dir(album)
    _refuse_linked_proposal(folder)
    if not folder.is_dir():
        return False
    os.replace(folder, run_dir / CONSUMED_DIR)
    ak_files.sync_folder(folder.parent)
    return True
