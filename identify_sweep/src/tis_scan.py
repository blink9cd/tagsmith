"""Read-only offline library scan for MusicBrainz IDs and pending identify proposals.

Walks `<library>/<Artist>/<Album>` via `ts_sweep_links.albums_and_links`, skips albums
reached through a link, probes MP3 tracks without writing, and inspects any existing
`.tagsmith-identify/.proposal/proposal.json`. Reusable by `tagsmith dock`'s library
proposal queue as well as `tagsmith identify-sweep --mode scan` and `--mode find`.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import tis_located  # noqa: F401 - puts identify, sweep, album, and shared libs on path
import ak_album
import ak_sweep_run
import ik_probe
import ti_proposal
import ts_sweep_links
from ak_errors import AlbumKitError
from ti_proposal import IDENTIFY_LAYOUT
from ts_errors import TagsmithError

#: Errors isolated per album so one unreadable entry does not abort the library scan.
_ALBUM_ERRORS = (TagsmithError, AlbumKitError, OSError)


def _quiet(_text: str) -> None:
    """Drop a diagnostic line when no notice callback is given."""


@dataclass(frozen=True)
class PendingIdentifyProposal:
    """One album holding a pending identify proposal, or why it cannot be read."""

    album: str
    auto_pick_mbid: str | None
    candidate_count: int
    top_mbid: str | None
    top_artist: str
    top_title: str
    top_score: float | None
    degraded_reason: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class LibraryIdentifyScan:
    """Offline summary of MusicBrainz ID state and pending proposals across a library."""

    library: Path
    rules_digest: str
    albums_scanned: int
    albums_skipped: int
    identified_albums: tuple[str, ...]
    missing_mbid_albums: tuple[str, ...]
    pending_proposals: tuple[PendingIdentifyProposal, ...]
    errors: tuple[str, ...]

    @property
    def identified_count(self) -> int:
        """Number of albums carrying consistent MusicBrainz IDs."""
        return len(self.identified_albums)

    @property
    def missing_mbid_count(self) -> int:
        """Number of albums missing or carrying inconsistent MusicBrainz IDs."""
        return len(self.missing_mbid_albums)

    @property
    def pending_count(self) -> int:
        """Number of albums holding a pending (or unreadable) proposal record."""
        return len(self.pending_proposals)


def read_pending_proposal(album: Path, name: str) -> PendingIdentifyProposal | None:
    """Read *album*'s pending identify proposal, returning `None` when none exists."""
    if not os.path.lexists(ti_proposal.proposal_dir(album)):
        return None
    try:
        proposal = ti_proposal.load_proposal(album)
    except _ALBUM_ERRORS as error:
        return PendingIdentifyProposal(
            album=name,
            auto_pick_mbid=None,
            candidate_count=0,
            top_mbid=None,
            top_artist="",
            top_title="",
            top_score=None,
            error=str(error),
        )
    if proposal is None:
        return None
    idx = (
        proposal.selected_index
        if 0 <= proposal.selected_index < len(proposal.candidates)
        else 0
    )
    top = proposal.candidates[idx] if proposal.candidates else None
    return PendingIdentifyProposal(
        album=name,
        auto_pick_mbid=proposal.auto_pick_mbid,
        candidate_count=len(proposal.candidates),
        top_mbid=None if top is None else top.mbid,
        top_artist="" if top is None else top.artist,
        top_title="" if top is None else top.title,
        top_score=None if top is None else top.score,
        degraded_reason=proposal.degraded_reason,
    )


def pending_proposals(
    library: Path, notice: Callable[[str], None] = _quiet
) -> tuple[PendingIdentifyProposal, ...]:
    """Return every non-linked album under *library* holding a pending proposal."""
    found: list[PendingIdentifyProposal] = []

    def _on_skip(artist: str) -> None:
        notice(f"skipped artist {artist}: cannot list folder")

    for album in ts_sweep_links.albums_and_links(library, on_skip=_on_skip):
        name = album.relative_to(library).as_posix()
        if ak_sweep_run.linked_now(album, library):
            notice(f"skipped album {name}: reached through a link; proposal not read")
            continue
        if not os.path.lexists(ti_proposal.proposal_dir(album)):
            continue
        pending = read_pending_proposal(album, name)
        if pending is not None:
            found.append(pending)
    return tuple(found)


def scan_library_identify(
    library_dir: Path,
    *,
    rules_digest: str = "",
    notice: Callable[[str], None] | None = None,
) -> LibraryIdentifyScan:
    """Walk *library_dir* offline and summarize MBID consistency and pending proposals."""
    say = _quiet if notice is None else notice
    errors: list[str] = []
    identified: list[str] = []
    missing: list[str] = []
    pending: list[PendingIdentifyProposal] = []
    scanned = 0
    skipped = 0

    def _on_skip(artist: str) -> None:
        msg = f"skipped artist {artist}: cannot list folder"
        errors.append(msg)
        say(msg)

    for album in ts_sweep_links.albums_and_links(library_dir, on_skip=_on_skip):
        name = album.relative_to(library_dir).as_posix()
        if ak_sweep_run.linked_now(album, library_dir):
            skipped += 1
            say(
                f"skipped album {name}: reached through a link or outside the "
                "library; not scanned"
            )
            continue
        try:
            found = ak_album.discover_tracks(album, IDENTIFY_LAYOUT)
            allowed = frozenset(p.relative_to(album).as_posix() for p in found.tracks)
            probes = ti_proposal.probe_mp3_album(album, allowed_paths=allowed)
        except _ALBUM_ERRORS as error:
            errors.append(f"{name}: {error}")
            continue
        scanned += 1
        if ik_probe.album_has_consistent_mbids(probes):
            identified.append(name)
        else:
            missing.append(name)
        item = read_pending_proposal(album, name)
        if item is not None:
            pending.append(item)

    return LibraryIdentifyScan(
        library=library_dir,
        rules_digest=rules_digest,
        albums_scanned=scanned,
        albums_skipped=skipped,
        identified_albums=tuple(identified),
        missing_mbid_albums=tuple(missing),
        pending_proposals=tuple(pending),
        errors=tuple(errors),
    )
