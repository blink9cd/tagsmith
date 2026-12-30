"""The undo state: which half of tagsmith, if either, an undo can take next.

Each half restores the whole raw tag section on undo, so only the newer of the two
halves' pending runs can be undone without reverting the other's later work; that is
the rule `ts_peer_runs` refuses on. This module computes it instead of refusing, with
the same reading of "undone" (`ts_peer_runs.is_fully_undone`), so the answer and the
refusal can never disagree. `undo_state_counts` gives it as the two counts a counts
line carries, `undo_state_suffix` gives them to a finished run's report, and
`select_undo_run` picks the run an undo takes.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Final, Literal

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_run_folders
import ts_layout
import ts_peer_runs
from ak_errors import NoRunError
from ak_layout import ToolLayout

#: The half an undo can take next: tags, art, identify, genres, or none.
UndoNext = Literal["tags", "art", "identify", "genres", "none"]
#: A pending undo half name.
UndoHalf = Literal["tags", "art", "identify", "genres"]
#: The counts-line field naming the tag half's undo.
UNDO_TAGS_FIELD: Final = "undo tags"
#: The counts-line field naming the art half's undo.
UNDO_ART_FIELD: Final = "undo art"
#: The counts-line field naming the identify half's undo.
UNDO_IDENTIFY_FIELD: Final = "undo identify"
#: The counts-line field naming the health genres half's undo.
UNDO_GENRES_FIELD: Final = "undo genres"
#: Hidden folder under an album holding health undo metadata (`th_genres_io`).
_HEALTH_DIR_NAME: Final = ts_peer_runs.HEALTH_DIR_NAME
#: Subdirectory holding genre backup runs (`th_genres_io`).
_GENRES_SUBDIR_NAME: Final = ts_peer_runs.GENRES_SUBDIR_NAME
#: The three single-segment layouts checked by `undo_next` (order preserves tie-break).
_HALF_LAYOUTS: Final[
    tuple[tuple[Literal["tags", "art", "identify"], ToolLayout], ...]
] = (
    ("tags", ts_layout.TAGSMITH_LAYOUT),
    ("art", ts_layout.ART_PEER_LAYOUT),
    ("identify", ts_layout.IDENTIFY_PEER_LAYOUT),
)


def _newest_pending_genre_run(album: Path) -> Path | None:
    """Return the newest non-undone health genre run under *album*, or None."""
    health_dir = album / _HEALTH_DIR_NAME
    genres_dir = health_dir / _GENRES_SUBDIR_NAME
    for candidate in (health_dir, genres_dir):
        if ak_run_folders.is_link_or_junction(candidate):
            raise ak_run_folders.RunFolderLinkError(
                f"refusing symlinked health state path: {candidate}"
            )
    if not genres_dir.is_dir():
        return None
    runs: list[tuple[tuple[str, int], Path]] = []
    for entry in genres_dir.iterdir():
        if ak_run_folders.is_link_or_junction(entry) or not entry.is_dir():
            continue
        order = ak_run_folders.run_order(entry.name)
        if order is not None and ak_run_folders.manifest_present(entry):
            runs.append((order, entry))
    runs.sort(key=lambda pair: pair[0], reverse=True)
    for _order, run_dir in runs:
        if not ts_peer_runs.is_genre_run_undone(run_dir):
            return run_dir
    return None


def newest_pending_run(album: Path, layout: ToolLayout) -> Path | None:
    """The newest run of *layout* under *album* that is not fully undone, or None."""
    for run_dir in ak_run_folders.runs_newest_first(album, layout):
        if not ts_peer_runs.is_fully_undone(run_dir):
            return run_dir
    return None


def pending_halves(album: Path) -> tuple[UndoHalf, ...]:
    """Return all halves holding an un-accepted, non-undone run under *album*."""
    halves: list[UndoHalf] = [
        half
        for half, layout in _HALF_LAYOUTS
        if newest_pending_run(album, layout) is not None
    ]
    if _newest_pending_genre_run(album) is not None:
        halves.append("genres")
    return tuple(halves)


def _order(run_dir: Path) -> tuple[str, int]:
    """*run_dir*'s run order; it is always one, since only run-id names are listed.

    `ak_run_folders.run_order` is None only for a name that is no run id, and
    `runs_newest_first` lists no such folder, so the fallback is never taken.
    """
    order = ak_run_folders.run_order(run_dir.name)
    if order is None:  # pragma: no cover - runs_newest_first lists run ids only
        raise ValueError(f"not a run id: {run_dir.name}")
    return order


def undo_next(album: Path) -> UndoNext:
    """Which half's run an undo can take next: the newest of the pending runs."""
    pending: list[tuple[tuple[str, int], UndoHalf]] = [
        (_order(run_dir), half)
        for half, layout in _HALF_LAYOUTS
        if (run_dir := newest_pending_run(album, layout)) is not None
    ]
    genre_run = _newest_pending_genre_run(album)
    if genre_run is not None:
        pending.append((_order(genre_run), "genres"))
    if not pending:
        return "none"
    return max(pending, key=lambda pair: pair[0])[1]


def undo_state_counts(album: Path) -> tuple[tuple[str, int], ...]:
    """The undo state as counts-line fields for `ak_summary.counts_line`.

    Always emits ``undo tags`` and ``undo art`` (each 1 or 0). Appends
    ``("undo identify", 1)`` when the identify half holds the newest pending run,
    keeping existing 2-field output unchanged otherwise (including when a newer
    health genre run holds the stack, which sets both ``undo tags`` and ``undo art``
    to 0 so neither older half is offered).
    """
    after = undo_next(album)
    counts: tuple[tuple[str, int], ...] = (
        (UNDO_TAGS_FIELD, int(after == "tags")),
        (UNDO_ART_FIELD, int(after == "art")),
    )
    if after == "identify":
        return (*counts, (UNDO_IDENTIFY_FIELD, 1))
    return counts


def undo_state_suffix(
    album: Path, *, prog: str, notice: Callable[[str], None]
) -> tuple[tuple[str, int], ...]:
    """The undo state's counts-line fields for a finished run's report on *album*.

    The run is already finished, so a state that cannot be read never changes its exit
    code: the report goes out without the suffix, which a reader takes as no undo to
    offer (the safe direction), and one *notice* line, headed *prog*, says why.
    """
    try:
        return undo_state_counts(album)
    except (OSError, ak_run_folders.RunFolderLinkError) as error:
        notice(f"{prog}: undo state unreadable: {error}")
        return ()


def select_undo_run(
    album: Path, run_id: str | None, layout: ToolLayout, *, pending: bool
) -> Path:
    """The run folder an undo of *layout* under *album* takes.

    With *pending*, the newest run not fully undone, so a second undo moves on to the
    older run instead of taking the newest again; raise `NoRunError` when every run
    is undone. Otherwise run *run_id*, or the newest run (`ak_run_folders.select_run`).
    """
    if not pending:
        return ak_run_folders.select_run(album, run_id, layout)
    found = newest_pending_run(album, layout)
    if found is None:
        raise NoRunError(f"no run to undo under {album}")
    return found
