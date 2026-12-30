"""The four steps of `tagsmith fix`: tag apply, art apply, cover find, crop previews.

Each step takes and releases the album lock itself; fix holds it only to create its
record and snapshot prior run IDs. When tags made a run, art waits out that second so
run IDs stay ordered. The final save records any run made before a failure or Ctrl-C.
"""

from __future__ import annotations

import contextlib
import dataclasses
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Final, TypedDict, Unpack

import tf_located  # noqa: F401 - puts both halves and the shared libraries on sys.path
import ak_album
import ak_files
import ak_run_folders
import ta_apply
import ta_find
import ta_plan
import ta_read
import ta_scan
import tf_media
import tf_record
import ts_backup
import ts_run
from ak_album import HeldLock
from ak_errors import AlbumKitError
from ak_layout import ToolLayout
from ta_apply import ArtApplyReport
from ta_layout import ART_LAYOUT
from ta_modes import Wiring
from ta_plan import ApplyOptions
from ta_rules import ArtRules
from ta_scan import AlbumScan, ArtCheck
from ta_sources_config import SourcesConfig
from tf_record import NOT_REACHED, FixRecord, FixTrack
from ts_layout import TAGSMITH_LAYOUT
from ts_records import TrackOutcome
from ts_rules import Rules

#: Where one line of progress goes: stdout with ``--progress-lines``, else nowhere.
Emit = Callable[[str], None]
#: What a step can raise that is recorded as its failure, not fatal to the fix.
_STEP_ERRORS: Final = (AlbumKitError, OSError)
#: The start of a half's record line, which passes through unprefixed.
_RECORD_PREFIX: Final = "backup: "
#: The line printed before find asks the sources.
FINDING: Final = "Finding a cover"
#: The record's word for a step that failed.
STEP_ERROR: Final = "error"
#: The record's square words: a small mismatch, and a big one with its previews.
SMALL_MISMATCH: Final = "small mismatch"
BIG_MISMATCH: Final = "big mismatch"
#: Seconds between clock readings while the art step waits out the tag run's second.
_POLL_SECONDS: Final = 0.05
#: The longest that wait may take, by the monotonic clock: a little over the one second
#: a true clock needs, so a clock that is frozen or stepped back cannot hang the fix.
WAIT_LIMIT_SECONDS: Final = 1.5


class ClockStuckError(AlbumKitError):
    """The clock did not pass the tag run's second within `WAIT_LIMIT_SECONDS`."""


class _RecordChanges(TypedDict, total=False):
    """The record fields a step may set when it saves the record."""

    tags_run: str | None
    art_run: str | None
    find: str | None
    square: str | None
    off_square_text: str | None


@dataclass(frozen=True)
class StepError:
    """A step that failed, and why."""

    step: str
    message: str


@dataclass(frozen=True)
class FixReport:
    """What one fix did: its record, each step's own report, and what failed."""

    album: Path
    run_dir: Path
    record: FixRecord
    tags: ts_run.ApplyReport | None = None
    art: ArtApplyReport | None = None
    scan: AlbumScan | None = None
    find: ta_find.FindReport | None = None
    previews: tuple[str, ...] = ()
    step_errors: tuple[StepError, ...] = ()
    record_error: str | None = None
    detail_problems: tuple[str, ...] = ()

    @property
    def interrupted(self) -> bool:
        """True when a Ctrl-C stopped one half's run part-way."""
        return any(
            half is not None and half.interrupted for half in (self.tags, self.art)
        )


@dataclass
class _Fixing:
    """One fix as it goes, so each step is a short function."""

    album: Path
    run_dir: Path
    wiring: Wiring
    emit: Emit
    tracks: dict[str, FixTrack]
    record: FixRecord
    details: tf_media.RunDetails
    tags: ts_run.ApplyReport | None = None
    art: ArtApplyReport | None = None
    scan: AlbumScan | None = None
    find: ta_find.FindReport | None = None
    previews: tuple[str, ...] = ()
    errors: list[StepError] = field(default_factory=list)
    record_error: str | None = None
    tags_started: datetime | None = None
    tag_runs_before: frozenset[str] = frozenset()
    art_runs_before: frozenset[str] = frozenset()
    monotonic: Callable[[], float] = time.monotonic

    def save(self, **changes: Unpack[_RecordChanges]) -> None:
        """Rewrite the record with *changes*, keeping any write failure as `record_error`."""
        step_errors = tuple(f"{e.step}: {e.message}" for e in self.errors)
        self.record = dataclasses.replace(
            self.record,
            tracks=tuple(self.tracks.values()),
            step_errors=step_errors,
            **changes,
        )
        if self.details.has_unread(self.record):
            self.record = self.details.with_known(self.record)
            # The full save below holds all of this one, so it alone reports a failure.
            with contextlib.suppress(*ak_files.RECORD_ERRORS):
                tf_record.write_record(self.run_dir, self.record)
        # A tag step that raised left no report, and the old names in the record.
        renamed = self.tags is not None
        self.record = self.details.fill(self.record, renamed=renamed)
        try:
            tf_record.write_record(self.run_dir, self.record)
        except ak_files.RECORD_ERRORS as error:
            self.record_error = (
                f"could not write the fix record in {self.run_dir}: {error}"
            )

    def fail(self, step: str, error: Exception) -> None:
        """Keep *step*'s failure."""
        self.errors.append(StepError(step, str(error)))

    def report(self) -> FixReport:
        """The finished fix's report."""
        return FixReport(
            self.album,
            self.run_dir,
            self.record,
            self.tags,
            self.art,
            self.scan,
            self.find,
            self.previews,
            tuple(self.errors),
            self.record_error,
            self.details.problems,
        )


def _prefixed(emit: Emit, step: str) -> Emit:
    """A half's progress output, each track's count headed *step*.

    Its record line and the art half's stages, which name themselves, pass as they are.
    """

    def send(line: str) -> None:
        as_is = line.startswith(_RECORD_PREFIX) or line in ta_plan.STAGES
        emit(line if as_is else f"{step}: {line}")

    return send


def _start(
    album: Path, wiring: Wiring
) -> tuple[Path, list[str], Path, HeldLock, frozenset[str], frozenset[str]]:
    """The album, its tracks' paths, new record folder/lock, and prior run-id sets.

    The album lock is taken only to create the record and snapshot prior run IDs, so
    a fix refused for a held lock leaves no record, and it is released before the first
    step takes it again.
    """
    resolved = ak_album.resolve_album(album)
    # Discovery refuses an album with no tracks (`AlbumUnusableError`).
    found = ak_album.discover_tracks(resolved, TAGSMITH_LAYOUT)
    paths = [ak_album.album_relative(resolved, path) for path in found.tracks]
    run_id = ts_backup.run_id_base(wiring.now())
    with ak_album.album_lock(resolved, TAGSMITH_LAYOUT, acquire=wiring.acquire_lock):
        tag_runs_before = ak_run_folders.run_ids(resolved, TAGSMITH_LAYOUT)
        art_runs_before = ak_run_folders.run_ids(resolved, ART_LAYOUT)
        run_dir, running = tf_record.start_running(
            resolved, run_id, paths, wiring.acquire_lock
        )
    return resolved, paths, run_dir, running, tag_runs_before, art_runs_before


def _prepare(
    resolved: Path,
    paths: list[str],
    run_dir: Path,
    wiring: Wiring,
    emit: Emit,
    prior_runs: tuple[frozenset[str], frozenset[str]],
) -> _Fixing:
    """Announce the record in *run_dir* and set up the fix's state."""
    emit(f"record: {tf_record.record_folder(run_dir)}")
    record = tf_record.initial_record(paths)
    tracks = {track.path: track for track in record.tracks}
    details = tf_media.RunDetails(resolved, run_dir)
    tag_before, art_before = prior_runs
    return _Fixing(
        resolved,
        run_dir,
        wiring,
        emit,
        tracks,
        record,
        details,
        tag_runs_before=tag_before,
        art_runs_before=art_before,
    )


def _set_verdicts(
    fixing: _Fixing, outcomes: tuple[tuple[str, TrackOutcome], ...], *, half: str
) -> None:
    """Give each track in *outcomes* its verdict and error in *half*."""
    for path, outcome in outcomes:
        unseen = tf_record.fix_track(path, NOT_REACHED, NOT_REACHED)
        track = fixing.tracks.get(path, unseen)
        verdicts = {"tags": track.tags, "art": track.art, half: outcome.status.value}
        error = tf_record.with_half_error(track.error, half, outcome.error)
        fixing.tracks[path] = tf_record.fix_track(path, **verdicts, error=error)


def _follow_renames(fixing: _Fixing, renamed: tuple[tuple[str, str], ...]) -> None:
    """Name each track the tag half renamed by its new path, keeping the order."""
    moved = dict(renamed)
    fixing.tracks = {
        moved.get(path, path): dataclasses.replace(track, path=moved.get(path, path))
        for path, track in fixing.tracks.items()
    }


def _tags_step(fixing: _Fixing, rules: Rules) -> bool:
    """Step 1, the tag apply; True when the art steps may follow it."""
    started = fixing.wiring.now()
    try:
        report = ts_run.apply_album(
            fixing.album,
            rules,
            dry_run=False,
            acquire_lock=fixing.wiring.acquire_lock,
            started=started,
            progress_out=_prefixed(fixing.emit, "tags"),
        )
    except _STEP_ERRORS as error:
        fixing.fail("tags", error)
        fixing.save()
        return False
    fixing.tags = report
    _set_verdicts(fixing, report.outcomes, half="tags")
    _follow_renames(fixing, report.renamed)
    fixing.tags_started = started if report.run_id is not None else None
    fixing.save(tags_run=report.run_id)
    stopped = report.interrupted or bool(report.not_reached)
    return not (report.has_errors or stopped or report.record_error is not None)


def _wait_past_tag_run(fixing: _Fixing) -> None:
    """When the tag step made a run, poll the clock until its second has passed.

    Raise `ClockStuckError` once `WAIT_LIMIT_SECONDS` pass on the monotonic clock.
    """
    started = fixing.tags_started
    if started is None:
        return
    tag_second = ts_backup.run_id_base(started)
    deadline = fixing.monotonic() + WAIT_LIMIT_SECONDS
    while ts_backup.run_id_base(fixing.wiring.now()) <= tag_second:
        if fixing.monotonic() > deadline:
            raise ClockStuckError(
                f"the clock did not pass the tag run's second ({tag_second}) within "
                f"{WAIT_LIMIT_SECONDS} s; the art fixes were not made"
            )
        time.sleep(_POLL_SECONDS)


def _art_verdicts(fixing: _Fixing, report: ArtApplyReport) -> None:
    """Every track's art verdict: its outcome, not reached, or unchanged."""
    left = frozenset(report.not_reached)
    for path, track in fixing.tracks.items():
        art = NOT_REACHED if path in left else "unchanged"
        fixing.tracks[path] = tf_record.fix_track(
            path, track.tags, art, error=track.error
        )
    _set_verdicts(fixing, report.outcomes, half="art")


def _art_step(fixing: _Fixing, rules: ArtRules) -> bool:
    """Step 2, the picture-unchanged art apply; False when it was interrupted."""
    wiring = fixing.wiring
    seams = ta_apply.ApplyWiring(
        wiring.acquire_lock, wiring.now, wiring.run, wiring.which
    )
    try:
        _wait_past_tag_run(fixing)
        report = ta_apply.apply_album_art(
            fixing.album,
            rules,
            ApplyOptions(),
            seams,
            dry_run=False,
            progress_out=_prefixed(fixing.emit, "art"),
        )
    except _STEP_ERRORS as error:
        fixing.fail("art", error)
        fixing.save(art_run=_lookup_run(fixing, ART_LAYOUT, fixing.art_runs_before))
        return True
    fixing.art = report
    _art_verdicts(fixing, report)
    fixing.save(art_run=report.run_id)
    return not report.interrupted


def _scan(fixing: _Fixing, rules: ArtRules) -> AlbumScan | None:
    """A fresh scan of the cover after step 2, or None when the album cannot be read."""
    try:
        return ta_scan.scan_art(
            ta_read.read_album(fixing.album, rules.sidecar_name), rules
        )
    except _STEP_ERRORS as error:
        fixing.fail("scan", error)
        return None


def _find_step(
    fixing: _Fixing, rules: ArtRules, sources: SourcesConfig, scan: AlbumScan
) -> None:
    """Step 3, find, only when *scan* says the cover is missing or under the minimum."""
    if not scan.needs_find:
        fixing.save(find=ta_find.FindOutcome.NOT_NEEDED.value)
        return
    fixing.emit(FINDING)
    wiring = fixing.wiring
    seams = ta_find.FindWiring(
        wiring.fetch,
        wiring.run,
        wiring.which,
        wiring.acquire_lock,
        wiring.now,
        wiring.version,
    )
    try:
        report = ta_find.find_album(fixing.album, rules, sources, seams)
    except _STEP_ERRORS as error:
        fixing.fail("find", error)
        fixing.save(find=STEP_ERROR)
        return
    fixing.find = report
    fixing.save(find=report.outcome.value)


def write_square_previews(
    album: Path, rules: ArtRules, wiring: Wiring
) -> tuple[str, ...]:
    """Under the lock, write a big mismatch's two crop previews; return their names.

    The square plan is made with no crop, so a big mismatch is refused with its
    previews; only those are written, never a track or a sidecar. A cover that is
    no longer a big mismatch writes nothing.
    """
    with ak_album.album_lock(album, ART_LAYOUT, acquire=wiring.acquire_lock):
        scan = ta_scan.scan_art(ta_read.read_album(album, rules.sidecar_name), rules)
        if scan.square is None or not scan.square.big_mismatch:
            return ()
        plan = ta_plan.plan_apply(
            scan,
            rules,
            ApplyOptions(square=True),
            proposal=None,
            run=wiring.run,
            which=wiring.which,
        )
        if not plan.previews:  # pragma: no cover - a big mismatch with no crop has them
            return ()
        ta_apply.write_previews(album, dict(plan.previews))
        return tuple(sorted(plan.previews))


def _square_step(fixing: _Fixing, rules: ArtRules, scan: AlbumScan) -> None:
    """Step 4: for a big mismatch, the refused square plan's previews."""
    if not scan.has(ArtCheck.NOT_SQUARE) or scan.square is None:
        fixing.save(square=None)
        return
    if not scan.square.big_mismatch:
        fixing.save(square=SMALL_MISMATCH)
        return
    try:
        fixing.previews = write_square_previews(fixing.album, rules, fixing.wiring)
    except _STEP_ERRORS as error:
        fixing.fail("square", error)
        fixing.save(square=STEP_ERROR)
        return
    fixing.save(square=BIG_MISMATCH if fixing.previews else None)


def run_fix(
    album: Path,
    rules: Rules,
    art_rules: ArtRules,
    sources: SourcesConfig,
    wiring: Wiring,
    *,
    emit: Emit,
    monotonic: Callable[[], float] | None = None,
) -> FixReport:
    """Run the four steps on *album* in order and return what they did.

    *emit* receives the record line, each half's progress (headed ``tags:`` or
    ``art:``, its ``backup:`` line and stages as they are), and `FINDING` before find. *monotonic*
    (`time.monotonic` when None, read at the call) bounds the wait before the art step.
    The record's own lock is held throughout, so accept and prune leave the fix alone.
    """
    resolved, paths, run_dir, running, tag_before, art_before = _start(album, wiring)
    try:
        fixing = _prepare(
            resolved, paths, run_dir, wiring, emit, (tag_before, art_before)
        )
        fixing.monotonic = monotonic or time.monotonic
        return _run_steps(fixing, rules, art_rules, sources)
    finally:
        running.release()


def _run_steps(
    fixing: _Fixing, rules: Rules, art_rules: ArtRules, sources: SourcesConfig
) -> FixReport:
    """The four steps, and the final save whatever stops them."""
    try:
        if _tags_step(fixing, rules) and _art_step(fixing, art_rules):
            fixing.scan = _scan(fixing, art_rules)
            if fixing.scan is not None:
                fixing.save(off_square_text=tf_media.off_square_text(fixing.scan))
                _find_step(fixing, art_rules, sources, fixing.scan)
                _square_step(fixing, art_rules, fixing.scan)
    finally:
        _save_final(fixing)
    return fixing.report()


def _save_final(fixing: _Fixing) -> None:
    """Save the record once more, naming any run made during the fix and not yet named.

    Runs even when a Ctrl-C stops a step, so the record left behind is the last word.
    """
    record = fixing.record
    fixing.save(
        tags_run=record.tags_run
        or _lookup_run(fixing, TAGSMITH_LAYOUT, fixing.tag_runs_before),
        art_run=record.art_run
        or _lookup_run(fixing, ART_LAYOUT, fixing.art_runs_before),
    )


def _lookup_run(
    fixing: _Fixing, layout: ToolLayout, before: frozenset[str]
) -> str | None:
    """`tf_record.new_run` failing soft: kept as a record error, never raised."""
    try:
        return tf_record.new_run(fixing.album, layout, before)
    except _STEP_ERRORS as error:
        msg = f"could not list the runs this fix made: {error}"
        fixing.record_error = (
            f"{fixing.record_error}; {msg}" if fixing.record_error else msg
        )
        return None
