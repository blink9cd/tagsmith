"""`find`: ask the sources in order, measure what matches, and propose the best cover.

Nothing in the album changes but the proposal folder, and the album lock is held only
while that folder is written, so a long search never blocks a tag run. A source that
cannot be asked is a note, never the end of the search.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_album
import ta_download
import ta_http
import ta_image
import ta_match
import ta_proposal
import ta_rank
import ta_read
import ta_scan
import ta_source_apple
import ta_source_caa
import ta_source_deezer
import ta_source_discogs
import ta_square
import ta_strip
from ak_album import AcquireLock
from ta_layout import ART_LAYOUT
from ta_proposal import OtherCandidate, Proposal
from ta_rules import ArtRules
from ta_sources_config import SourcesConfig
from ta_types import (
    SOURCE_LABELS,
    SOURCE_ORDER,
    AlbumTags,
    Candidate,
    CropKind,
    Fetch,
    ImageFormat,
    MatchKind,
    Measured,
    Query,
    RunTool,
    SourceName,
    SourceUnavailableError,
    Which,
)


class FindOutcome(StrEnum):
    """How a `find` ended."""

    PROPOSED = "proposed"
    NOT_NEEDED = "not_needed"
    NOTHING_FOUND = "nothing_found"
    NO_QUERY = "no_query"


@dataclass(frozen=True)
class FindReport:
    """What `find` did for one album."""

    album: Path
    outcome: FindOutcome
    proposal: Proposal | None
    notes: tuple[str, ...]
    below_min: str | None = None


@dataclass(frozen=True)
class FindWiring:
    """The seams `find` uses: network, jpegtran, lock, clock, version."""

    fetch: Fetch
    run: RunTool
    which: Which
    acquire_lock: AcquireLock
    now: Callable[[], datetime]
    version: str


def query_for(tags: AlbumTags) -> Query | None:
    """The query for *tags*, or None without an artist and an album."""
    if not tags.album_artist or not tags.album:
        return None
    return Query(tags.album_artist, tags.album, tags.year, tags.track_count)


def _search(
    source: SourceName,
    query: Query,
    config: SourcesConfig,
    rules: ArtRules,
    fetch: Fetch,
    headers: Mapping[str, str],
) -> tuple[Candidate, ...]:
    """Ask one source."""
    if source is SourceName.APPLE:
        return ta_source_apple.search_apple(
            query, fetch, headers=headers, max_px=rules.max_px
        )
    if source is SourceName.CAA:
        return ta_source_caa.search_caa(query, fetch, headers=headers)
    if source is SourceName.DISCOGS:
        assert config.discogs_token is not None  # is_on is false without one
        return ta_source_discogs.search_discogs(
            query, fetch, headers=headers, token=config.discogs_token
        )
    return ta_source_deezer.search_deezer(query, fetch, headers=headers)


def _dropped_notes(
    source: SourceName,
    query: Query,
    kinds: list[tuple[Candidate, MatchKind | None]],
) -> list[str]:
    """One note for each candidate *source* offered that does not match the tags."""
    label = SOURCE_LABELS[source]
    return [
        f"{label}: {c.album} by {c.artist} does not match {query.album} "
        f"by {query.artist}"
        for c, kind in kinds
        if kind is None
    ]


def gather(
    query: Query, config: SourcesConfig, rules: ArtRules, wiring: FindWiring
) -> tuple[list[tuple[Candidate, MatchKind]], list[str]]:
    """Every matching candidate from every enabled source, and a note per failure."""
    matched: list[tuple[Candidate, MatchKind]] = []
    notes: list[str] = []
    for source in SOURCE_ORDER:
        if not config.is_on(source):
            continue
        # Only MusicBrainz (the Cover Art Archive's search) is sent the contact.
        contact = config.contact if source is SourceName.CAA else None
        headers = ta_http.base_headers(wiring.version, contact)
        try:
            found = _search(source, query, config, rules, wiring.fetch, headers)
        except SourceUnavailableError as error:
            notes.append(str(error))
            continue
        kinds = [(c, ta_match.match_kind(query, c)) for c in found]
        hits = [(c, k) for c, k in kinds if k is not None]
        notes.extend(_dropped_notes(source, query, kinds))
        if not hits:
            notes.append(f"{SOURCE_LABELS[source]}: no matching album")
        matched.extend(hits)
    return matched, notes


def proposal_images(
    best: Measured, rules: ArtRules, wiring: FindWiring
) -> tuple[CropKind, dict[str, bytes]]:
    """The proposal image(s) for *best*: squared, metadata-free JPEG."""
    info = best.info
    plan = ta_square.plan_square(info.width, info.height, rules.ask_ratio)
    if plan.big_mismatch:
        split = ta_square.plan_square(
            info.width, info.height, rules.ask_ratio, CropKind.SPLIT
        )
        return CropKind.CENTER, {
            ta_proposal.image_name(CropKind.CENTER): ta_image.render_square(
                best.data, plan
            ),
            ta_proposal.image_name(CropKind.SPLIT): ta_image.render_square(
                best.data, split
            ),
        }
    name = ta_proposal.image_name(plan.kind)
    if plan.kind is CropKind.NONE and info.format is ImageFormat.JPEG:
        clean = best.data
        if info.has_metadata:
            clean = ta_strip.strip_picture(
                best.data, info.format, run=wiring.run, which=wiring.which
            )
        return plan.kind, {name: clean}
    return plan.kind, {name: ta_image.render_square(best.data, plan)}


def _others(others: Sequence[Measured]) -> tuple[OtherCandidate, ...]:
    """The runners-up as the proposal records them."""
    return tuple(
        OtherCandidate(
            m.candidate.source,
            m.candidate.image_url,
            m.info.width,
            m.info.height,
            m.kind,
        )
        for m in others
    )


def _proposal(
    choice: ta_rank.Choice, crop: CropKind, rules: ArtRules, wiring: FindWiring
) -> Proposal:
    """The record for the chosen candidate."""
    best = choice.best
    c = best.candidate
    return Proposal(
        source=c.source,
        artist=c.artist,
        album=c.album,
        image_url=c.image_url,
        kind=best.kind,
        width=best.info.width,
        height=best.info.height,
        below_min=choice.below_min,
        found=wiring.now().isoformat(),
        rules_digest=rules.digest,
        crop=crop,
        images=(),
        others=_others(choice.others),
    )


def _unmeasured_notes(
    matched: Sequence[tuple[Candidate, MatchKind]],
    kept: Sequence[tuple[Candidate, MatchKind]],
) -> list[str]:
    """A note for each source whose matches past the per-source limit were skipped."""
    notes: list[str] = []
    for source in SOURCE_ORDER:
        lost = sum(c.source is source for c, _k in matched) - sum(
            c.source is source for c, _k in kept
        )
        if lost:
            noun = "cover" if lost == 1 else "covers"
            notes.append(
                f"{SOURCE_LABELS[source]}: {lost} more matching {noun} not "
                f"measured (limit {ta_rank.MAX_MEASURED_PER_SOURCE})"
            )
    return notes


def find_album(
    album: Path,
    rules: ArtRules,
    config: SourcesConfig,
    wiring: FindWiring,
    *,
    force: bool = False,
) -> FindReport:
    """Search for *album*'s cover and write a proposal, only when needed or forced."""
    art = ta_read.read_album(album, rules.sidecar_name)
    if not force and not ta_scan.scan_art(art, rules).needs_find:
        return FindReport(art.album, FindOutcome.NOT_NEEDED, None, ())
    query = query_for(art.tags)
    if query is None:
        return FindReport(
            art.album,
            FindOutcome.NO_QUERY,
            None,
            ("the tracks name no album artist and album",),
        )
    matched, notes = gather(query, config, rules, wiring)
    kept = ta_rank.to_measure(matched)
    notes += _unmeasured_notes(matched, kept)
    measured, failures = ta_download.measure(
        wiring.fetch,
        kept,
        lambda url: ta_http.headers_for(url, wiring.version, config.contact),
    )
    notes += failures
    choice = ta_rank.choose(measured, rules.min_px)
    if choice is None:
        return FindReport(art.album, FindOutcome.NOTHING_FOUND, None, tuple(notes))
    crop, images = proposal_images(choice.best, rules, wiring)
    proposal = _proposal(choice, crop, rules, wiring)
    with ak_album.album_lock(art.album, ART_LAYOUT, acquire=wiring.acquire_lock):
        ta_proposal.write_proposal(art.album, proposal, images)
    below = (
        ta_rank.below_min_message(choice, rules.min_px) if choice.below_min else None
    )
    return FindReport(art.album, FindOutcome.PROPOSED, proposal, tuple(notes), below)
