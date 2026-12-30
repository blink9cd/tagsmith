"""The find sweep: collect proposals across a library under each source's rate limit.

`find` changes only an album's proposal folder, so it runs in-process, one album at a
time, with no child. One `Pacer` is built per sweep and wrapped around the fetch seam,
so MusicBrainz's one request a second (and every other host's interval) holds across
albums, not just within one. Each album's outcome is a line in the find ledger, apart
from the apply ledger, so a later run skips albums already searched under the same
rules. An album that fails is reported and the sweep goes on; the sweep's exit is
non-zero when any failed. The report lists every album left holding a proposal.

Before each album it prints ``[i/N] <album>`` with `ak_progress`'s elapsed and time-left
suffix, timed by the same clock the pacer reads, so rate-limit waits count toward each
album's cost. Every album searched counts as a visit, those found not to need a cover
included: they are spread through the library, so averaging over them predicts the
rest. Albums the ledger already holds are not in the count, and linked ones not visits.
"""

from __future__ import annotations

import dataclasses
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import tas_located  # noqa: F401 - puts the art and tag halves and album_kit on sys.path
import ak_sweep_base
import ak_sweep_run
import ta_find
import ta_layout
import ta_pace
import ta_proposal
import tas_ledger
import ts_sweep_ledger
import ts_sweep_links
from ak_errors import AlbumKitError
from ak_progress import SweepTimer
from ak_sweep_run import StopReason
from ta_find import FindOutcome, FindWiring
from ta_rules import ArtRules
from ta_sources_config import SourcesConfig
from ta_types import ArtError
from ts_errors import TagsmithError
from ts_sweep_ledger import VisitRecord, VisitStatus

#: What one album's search can raise that fails that album, not the sweep.
_ALBUM_ERRORS = (ArtError, TagsmithError, AlbumKitError, OSError)
#: Outcomes whose ledger record lets a later run skip the album.
_STATUS_OF: dict[FindOutcome, VisitStatus] = {
    FindOutcome.PROPOSED: VisitStatus.OK,
    FindOutcome.NOTHING_FOUND: VisitStatus.OK,
    FindOutcome.NOT_NEEDED: VisitStatus.CLEAN,
    FindOutcome.NO_QUERY: VisitStatus.FAILED,
}


def _quiet(_text: str) -> None:
    """Drop a progress line."""


@dataclass(frozen=True)
class FindSweepOptions:
    """How one find sweep runs; `clock` and `sleep` drive its pacing and pauses."""

    environ: Mapping[str, str]
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    limit: int | None = None
    pause_seconds: float = 0.0
    stop_after: int | None = None
    restart: bool = False
    progress: Callable[[str], None] = _quiet


@dataclass(frozen=True)
class PendingProposal:
    """An album holding a proposal, or the reason its proposal cannot be read."""

    album: str
    source: str | None
    width: int
    height: int
    kind: str
    below_min: bool
    error: str | None = None


@dataclass(frozen=True)
class FindSweepReport:
    """Complete result of one find sweep."""

    library: Path
    rules_digest: str
    ledger: Path
    visited: int
    skipped: int
    linked: int
    proposed: int
    not_needed: int
    nothing_found: int
    errors: tuple[str, ...]
    notes: tuple[str, ...]
    pending: tuple[PendingProposal, ...]
    remaining: int
    stop: StopReason
    ledger_problems: tuple[str, ...]

    @property
    def has_errors(self) -> bool:
        """True when an album failed or `--stop-after` halted the run."""
        return bool(self.errors) or self.stop is StopReason.REFUSALS


@dataclass
class _Tally:
    """The counts and lines a sweep accumulates."""

    visited: int = 0
    linked: int = 0
    proposed: int = 0
    not_needed: int = 0
    nothing_found: int = 0
    streak: int = 0
    errors: list[str] = dataclasses.field(default_factory=list)
    notes: list[str] = dataclasses.field(default_factory=list)

    def add(self, name: str, status: VisitStatus, report: ta_find.FindReport) -> None:
        """Count *report* for album *name*."""
        self.notes.extend(f"{name}: {note}" for note in report.notes)
        if report.outcome is FindOutcome.PROPOSED:
            self.proposed += 1
        elif report.outcome is FindOutcome.NOT_NEEDED:
            self.not_needed += 1
        elif report.outcome is FindOutcome.NOTHING_FOUND:
            self.nothing_found += 1
        else:
            self.errors.append(f"{name}: {report.notes[0]}")
        self.streak = self.streak + 1 if status is VisitStatus.FAILED else 0

    def fail(self, name: str, error: Exception) -> None:
        """Count a failed album."""
        self.errors.append(f"{name}: {error}")
        self.streak += 1


def _utc_iso(now: datetime) -> str:
    """An ISO-8601 UTC timestamp ending with ``Z``."""
    return now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _record(
    name: str, status: VisitStatus, rules: ArtRules, now: datetime
) -> VisitRecord:
    """The ledger line for one visited album."""
    return VisitRecord(
        album=name,
        status=status,
        rules_digest=rules.digest,
        errors=1 if status is VisitStatus.FAILED else 0,
        recorded_at=_utc_iso(now),
    )


def _read_ledger(
    ledger: Path, restart: bool
) -> tuple[tuple[VisitRecord, ...], tuple[str, ...]]:
    """The ledger's records and problems; `--restart` empties it first."""
    if restart:
        ts_sweep_ledger.clear_ledger(ledger)
        return (), ()
    return ts_sweep_ledger.read_ledger(ledger)


def pending_proposals(
    library: Path, notice: Callable[[str], None] = _quiet
) -> tuple[PendingProposal, ...]:
    """Every album under *library* that holds a proposal, in library order."""
    found: list[PendingProposal] = []
    for album in ts_sweep_links.albums_and_links(library):
        name = album.relative_to(library).as_posix()
        if ak_sweep_run.linked_now(album, library):
            notice(f"skipped album {name}: reached through a link; proposal not read")
            continue
        if not os.path.lexists(ta_layout.proposal_dir(album)):
            continue
        try:
            got = ta_proposal.read_proposal(album)
        except (ArtError, OSError) as error:
            found.append(PendingProposal(name, None, 0, 0, "", False, str(error)))
            continue
        if got is not None:
            p = got[0]
            source = None if p.source is None else p.source.value
            found.append(
                PendingProposal(
                    name, source, p.width, p.height, p.kind.value, p.below_min
                )
            )
    return tuple(found)


def _search(
    album: Path,
    name: str,
    rules: ArtRules,
    config: SourcesConfig,
    wiring: FindWiring,
    tally: _Tally,
) -> VisitStatus:
    """Search one album; return the status its ledger line records."""
    try:
        report = ta_find.find_album(album, rules, config, wiring)
    except _ALBUM_ERRORS as error:
        tally.fail(name, error)
        return VisitStatus.FAILED
    status = _STATUS_OF[report.outcome]
    tally.add(name, status, report)
    return status


@dataclass(frozen=True)
class _Seams:
    """What the visit loop reads: the inputs shared by every album."""

    library: Path
    rules: ArtRules
    config: SourcesConfig
    wiring: FindWiring
    options: FindSweepOptions
    ledger: Path


def _visit_one(
    album: Path, progress_line: str, seams: _Seams, tally: _Tally
) -> StopReason | None:
    """Visit one album after printing its *progress_line*: search, count, record.

    A stop reason ends the sweep.
    """
    name = album.relative_to(seams.library).as_posix()
    options = seams.options
    options.progress(progress_line)
    try:
        status = _search(album, name, seams.rules, seams.config, seams.wiring, tally)
    except KeyboardInterrupt:
        return StopReason.INTERRUPTED
    tally.visited += 1
    line = _record(name, status, seams.rules, seams.wiring.now())
    try:
        _, late = ak_sweep_base.finished_despite_ctrl_c(
            lambda: ts_sweep_ledger.append_record(seams.ledger, line)
        )
    except ak_sweep_run.LEDGER_ERRORS as error:
        options.progress(f"the ledger cannot be read or written: {error}")
        return StopReason.LEDGER
    if late:
        return StopReason.INTERRUPTED
    if options.stop_after is not None and tally.streak >= options.stop_after:
        return StopReason.REFUSALS
    return None


def _visit_all(
    todo: list[Path], seams: _Seams, tally: _Tally
) -> tuple[StopReason, int]:
    """Visit *todo* in order; return why it stopped and how many albums were left."""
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
            # An album cut off before its search ended was not visited, so it is left.
            return stop, left - (tally.visited - visited_before)
    return StopReason.FINISHED, 0


def _on_skip(options: FindSweepOptions) -> Callable[[str], None]:
    """The walk's reporter for an artist folder it cannot list."""
    return lambda artist: options.progress(
        f"skipped artist {artist}: cannot list folder"
    )


def run_find_sweep(
    library: Path,
    rules: ArtRules,
    config: SourcesConfig,
    wiring: FindWiring,
    options: FindSweepOptions,
) -> FindSweepReport:
    """Search every album in *library* that needs a cover, once, under shared pacing."""
    ledger = tas_ledger.find_ledger_path(library, options.environ)
    pacer = ta_pace.Pacer(ta_pace.HOST_INTERVALS, options.clock, options.sleep)
    paced = dataclasses.replace(wiring, fetch=ta_pace.paced(wiring.fetch, pacer))
    with ak_sweep_base.held(ak_sweep_base.lock_path(ledger)):
        records, problems = _read_ledger(ledger, options.restart)
        for problem in problems:
            options.progress(f"ledger warning ({ledger.name}): {problem}")
        done = ts_sweep_ledger.completed_albums(records, rules.digest)
        albums = ts_sweep_links.albums_and_links(library, on_skip=_on_skip(options))
        todo = [a for a in albums if a.relative_to(library).as_posix() not in done]
        tally = _Tally()
        seams = _Seams(library, rules, config, paced, options, ledger)
        stop, remaining = _visit_all(todo, seams, tally)
        pending = pending_proposals(library, options.progress)
    return FindSweepReport(
        library=library,
        rules_digest=rules.digest,
        ledger=ledger,
        visited=tally.visited,
        skipped=len(albums) - len(todo),
        linked=tally.linked,
        proposed=tally.proposed,
        not_needed=tally.not_needed,
        nothing_found=tally.nothing_found,
        errors=tuple(tally.errors),
        notes=tuple(tally.notes),
        pending=pending,
        remaining=remaining,
        stop=stop,
        ledger_problems=problems,
    )
