"""Online find sweep: search MusicBrainz/AcoustID under one shared pacer.

`--mode find` is the sole online pass of `tagsmith identify-sweep`. One
`ik_clients.MusicBrainzPacer` is constructed per sweep and passed into every
`identify_kit.identify_album` call so MusicBrainz's 1.0 s minimum monotonic spacing
holds *across* album boundaries, not just within a single album. Albums that already
carry consistent MBIDs are recorded `clean` and skipped unless `--force` is set.
Outcomes are persisted in `ledger-<16hex>-find.jsonl`, separate from the apply ledger.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import tis_located  # noqa: F401 - puts identify, sweep, album, and shared libs on path
import ak_album
import ak_sweep_base
import ak_sweep_run
import identify_kit
import ik_clients
import ik_probe
import ti_config
import ti_proposal
import tis_ledger
import tis_scan
import ts_rules
import ts_sweep_ledger
import ts_sweep_links
from ak_album import AcquireLock
from ak_errors import AlbumKitError
from ak_progress import SweepTimer
from ak_sweep_run import StopReason
from ti_config import IdentifySettings
from ti_proposal import IDENTIFY_LAYOUT
from tis_scan import PendingIdentifyProposal
from ts_errors import TagsmithError
from ts_sweep_ledger import VisitRecord, VisitStatus

#: Exceptions isolated to one album so the find sweep continues to remaining albums.
_ALBUM_ERRORS = (
    ValueError,
    ik_clients.IdentifyClientError,
    TagsmithError,
    AlbumKitError,
    OSError,
)


def _quiet(_text: str) -> None:
    """Drop a progress line when no callback is provided."""


@dataclass(frozen=True)
class FindSweepWiring:
    """External seams injected into `run_find_sweep` for deterministic testing."""

    acquire_lock: AcquireLock
    now: Callable[[], datetime]
    version: str
    run_fn: ik_clients.RunFn | None = None
    fetch_fn: ik_clients.FetchFn | None = None
    which_fn: identify_kit.WhichFn | None = None


@dataclass(frozen=True)
class FindSweepOptions:
    """Runtime options for one find sweep; `clock` and `sleep` drive shared pacing."""

    environ: Mapping[str, str]
    rules_path: Path | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    limit: int | None = None
    pause_seconds: float = 0.0
    stop_after: int | None = None
    restart: bool = False
    force: bool = False
    progress: Callable[[str], None] = _quiet


@dataclass(frozen=True)
class FindSweepReport:
    """Complete outcome of one identify find sweep."""

    library: Path
    rules_digest: str
    ledger: Path
    visited: int
    skipped: int
    linked: int
    proposed: int
    auto_pick_ready: int
    already_identified: int
    nothing_found: int
    errors: tuple[str, ...]
    pending: tuple[PendingIdentifyProposal, ...]
    remaining: int
    stop: StopReason
    ledger_problems: tuple[str, ...]

    @property
    def has_errors(self) -> bool:
        """True when any album failed or `--stop-after` halted the sweep."""
        return bool(self.errors) or self.stop is StopReason.REFUSALS


@dataclass
class _Tally:
    """Mutable counters accumulated across albums in a find sweep."""

    visited: int = 0
    linked: int = 0
    proposed: int = 0
    auto_pick_ready: int = 0
    already_identified: int = 0
    nothing_found: int = 0
    streak: int = 0
    errors: list[str] = dataclasses.field(default_factory=list)

    def fail(self, name: str, error: Exception) -> None:
        """Record one album failure and advance the consecutive failure streak."""
        self.errors.append(f"{name}: {error}")
        self.streak += 1


@dataclass(frozen=True)
class _Seams:
    """Shared context passed to each album visit inside one find sweep."""

    library: Path
    settings: IdentifySettings
    api_key: str | None
    wiring: FindSweepWiring
    options: FindSweepOptions
    pacer: ik_clients.MusicBrainzPacer
    ledger: Path
    rules_digest: str
    user_agent: str
    compilation_artist: str


def _utc_iso(now: datetime) -> str:
    """Format *now* as an ISO-8601 UTC timestamp ending in ``Z``."""
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(
    name: str, status: VisitStatus, rules_digest: str, now: datetime
) -> VisitRecord:
    """Build one ledger line for a visited album."""
    return VisitRecord(
        album=name,
        status=status,
        rules_digest=rules_digest,
        errors=1 if status is VisitStatus.FAILED else 0,
        recorded_at=_utc_iso(now),
    )


def _read_ledger(
    ledger: Path, restart: bool
) -> tuple[tuple[VisitRecord, ...], tuple[str, ...]]:
    """Read prior find-ledger records, or clear the ledger first when *restart* is set."""
    if restart:
        ts_sweep_ledger.clear_ledger(ledger)
        return (), ()
    return ts_sweep_ledger.read_ledger(ledger)


def _search_one(album: Path, name: str, seams: _Seams, tally: _Tally) -> VisitStatus:
    """Check MBID consistency, search under the shared pacer, and save any proposal."""
    try:
        found = ak_album.discover_tracks(album, IDENTIFY_LAYOUT)
        allowed = frozenset(p.relative_to(album).as_posix() for p in found.tracks)
        probes = ti_proposal.probe_mp3_album(album, allowed_paths=allowed)
        if not seams.options.force and ik_probe.album_has_consistent_mbids(probes):
            tally.already_identified += 1
            tally.streak = 0
            return VisitStatus.CLEAN
        result = identify_kit.identify_album(
            album,
            seams.settings.to_identify_config(),
            user_agent=seams.user_agent,
            api_key=seams.api_key,
            pacer=seams.pacer,
            extensions=frozenset({".mp3"}),
            run_fn=seams.wiring.run_fn,
            fetch_fn=seams.wiring.fetch_fn,
            sleep_fn=seams.options.sleep,
            which_fn=seams.wiring.which_fn,
        )
        proposal = ti_proposal.build_proposal(
            album,
            result,
            genre_policy=seams.settings.genre_policy,
            write_musicbrainz_ids=seams.settings.write_musicbrainz_ids,
            compilation_artist=seams.compilation_artist,
        )
        if not proposal.candidates:
            tally.nothing_found += 1
            tally.streak = 0
            return VisitStatus.OK
        with ak_album.album_lock(
            album, IDENTIFY_LAYOUT, acquire=seams.wiring.acquire_lock
        ):
            ti_proposal.save_proposal(album, proposal)
    except _ALBUM_ERRORS as error:
        tally.fail(name, error)
        return VisitStatus.FAILED
    tally.proposed += 1
    if proposal.auto_pick_mbid is not None:
        tally.auto_pick_ready += 1
    tally.streak = 0
    return VisitStatus.OK


def _visit_one(
    album: Path, progress_line: str, seams: _Seams, tally: _Tally
) -> StopReason | None:
    """Visit *album*, persist its ledger record, and report any stop reason."""
    name = album.relative_to(seams.library).as_posix()
    seams.options.progress(progress_line)
    try:
        status = _search_one(album, name, seams, tally)
    except KeyboardInterrupt:
        return StopReason.INTERRUPTED
    tally.visited += 1
    entry = _record(name, status, seams.rules_digest, seams.wiring.now())
    try:
        _, late = ak_sweep_base.finished_despite_ctrl_c(
            lambda: ts_sweep_ledger.append_record(seams.ledger, entry)
        )
    except ak_sweep_run.LEDGER_ERRORS as error:
        seams.options.progress(f"the ledger cannot be read or written: {error}")
        return StopReason.LEDGER
    if late:
        return StopReason.INTERRUPTED
    if (
        seams.options.stop_after is not None
        and tally.streak >= seams.options.stop_after
    ):
        return StopReason.REFUSALS
    return None


def _visit_all(
    todo: list[Path], seams: _Seams, tally: _Tally
) -> tuple[StopReason, int]:
    """Visit *todo* sequentially under the shared pacer; return ``(stop, remaining)``."""
    options = seams.options
    timer = SweepTimer(options.clock)
    for index, album in enumerate(todo):
        left = len(todo) - index
        if options.limit is not None and tally.visited >= options.limit:
            return StopReason.LIMIT, left
        name = album.relative_to(seams.library).as_posix()
        if ak_sweep_run.linked_now(album, seams.library):
            options.progress(f"skipped album {name}: reached through a link; not run")
            tally.linked += 1
            continue
        if tally.visited and options.pause_seconds:
            try:
                options.sleep(options.pause_seconds)
            except KeyboardInterrupt:
                return StopReason.INTERRUPTED, left
        visited_before = tally.visited
        line = f"[{index + 1}/{len(todo)}] {name}{timer.suffix(left)}"
        stop = _visit_one(album, line, seams, tally)
        if tally.visited > visited_before:
            timer.count_visit()
        if stop is not None:
            return stop, left - (tally.visited - visited_before)
    return StopReason.FINISHED, 0


def _completed_albums(
    records: Sequence[VisitRecord], rules_digest: str, *, force: bool
) -> frozenset[str]:
    """Return albums complete under *rules_digest*; *force* revisits `CLEAN` ones."""
    done = ts_sweep_ledger.completed_albums(records, rules_digest)
    if not force:
        return done
    latest: dict[str, VisitRecord] = {}
    for record in records:
        latest[record.album] = record
    return frozenset(
        name for name in done if latest[name].status is not VisitStatus.CLEAN
    )


def run_find_sweep(
    library: Path,
    settings: IdentifySettings,
    *,
    api_key: str | None,
    wiring: FindSweepWiring,
    options: FindSweepOptions,
    contact: str | None = None,
) -> FindSweepReport:
    """Search needing albums in *library* under one shared `MusicBrainzPacer`."""
    ledger = tis_ledger.find_ledger_path(library, options.environ)
    rules = ts_rules.load_rules(options.rules_path, options.environ)
    rules_digest = settings.digest()
    pacer = ik_clients.MusicBrainzPacer(
        ik_clients.MB_MIN_INTERVAL_SECONDS,
        clock_fn=options.clock,
        sleep_fn=options.sleep,
    )
    user_agent = ti_config.user_agent(wiring.version, contact)

    def _on_skip(artist: str) -> None:
        options.progress(f"skipped artist {artist}: cannot list folder")

    with ak_sweep_base.held(ak_sweep_base.lock_path(ledger)):
        records, problems = _read_ledger(ledger, options.restart)
        for problem in problems:
            options.progress(f"ledger warning ({ledger.name}): {problem}")
        done = _completed_albums(records, rules_digest, force=options.force)
        albums = ts_sweep_links.albums_and_links(library, on_skip=_on_skip)
        todo = [a for a in albums if a.relative_to(library).as_posix() not in done]
        tally = _Tally()
        seams = _Seams(
            library=library,
            settings=settings,
            api_key=api_key,
            wiring=wiring,
            options=options,
            pacer=pacer,
            ledger=ledger,
            rules_digest=rules_digest,
            user_agent=user_agent,
            compilation_artist=rules.naming.compilation_artist,
        )
        stop, remaining = _visit_all(todo, seams, tally)
        pending = tis_scan.pending_proposals(library, options.progress)

    return FindSweepReport(
        library=library,
        rules_digest=rules_digest,
        ledger=ledger,
        visited=tally.visited,
        skipped=len(albums) - len(todo),
        linked=tally.linked,
        proposed=tally.proposed,
        auto_pick_ready=tally.auto_pick_ready,
        already_identified=tally.already_identified,
        nothing_found=tally.nothing_found,
        errors=tuple(tally.errors),
        pending=pending,
        remaining=remaining,
        stop=stop,
        ledger_problems=problems,
    )
