"""Prune adapter over `ak_prune` with `TAGSMITH_LAYOUT` bound, and the fix records.

Removes undone runs, unfinished backups (no manifest), and leftover ``.pruning`` folders
while keeping active runs and the newest readable run whenever another active run exists.
The tag half's prune then removes each fix record whose runs are all gone
(`ts_fix_records`), under the same hold of the album lock.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_prune
import ak_run_folders
import ts_fix_records
import ts_manifest
from ak_album import AcquireLock, HeldLock, album_lock
from ak_delete import chosen_delete
from ak_layout import ToolLayout
from ak_prune import PRUNING_SUFFIX as PRUNING_SUFFIX
from ak_prune import Delete as Delete
from ak_prune import Found as Found
from ak_prune import Kind as Kind
from ak_prune import Outcome as Outcome
from ak_prune import PruneRow as PruneRow
from ak_prune import PruneRunInfo
from ak_prune import classify as classify
from ak_prune import judge as judge
from ak_prune import remove_folder as remove_folder
from ts_fix_records import FixRow
from ts_layout import TAGSMITH_LAYOUT


@dataclass(frozen=True)
class PruneReport(ak_prune.PruneReport):
    """A prune's run rows, and one row for each fix record; the counts cover both."""

    fixes: tuple[FixRow, ...] = ()

    @property
    def removed(self) -> int:
        """The folders removed, or that a dry run would remove."""
        return super().removed + sum(r.removes and r.error is None for r in self.fixes)

    @property
    def kept(self) -> int:
        """The folders kept by the rules."""
        return super().kept + sum(not r.removes for r in self.fixes)

    @property
    def errors(self) -> int:
        """The removals that failed."""
        return super().errors + sum(r.error is not None for r in self.fixes)


class _HeldByCaller:
    """The album lock as `ak_prune` takes it here: this module already holds it."""

    def release(self) -> None:
        """Leave the lock to its holder."""


def _already_held(_path: Path) -> HeldLock:
    """An `AcquireLock` for a caller that holds the lock."""
    return _HeldByCaller()


def _inspect_run(run_dir: Path) -> PruneRunInfo:
    """Inspect one tagsmith run folder for `ak_prune`."""
    manifest = ts_manifest.read_manifest(run_dir)
    return PruneRunInfo(state=manifest.state, displaced=False)


def scan(parent: Path, layout: ToolLayout = TAGSMITH_LAYOUT) -> tuple[Found, ...]:
    """Scan *parent* (a run folder of *layout*) for run-id entries and `.pruning` leftovers."""
    return ak_prune.scan(parent, _inspect_run, layout)


def prune_album(
    album: Path,
    *,
    dry_run: bool,
    acquire_lock: AcquireLock,
    delete: Delete | None = None,
    layout: ToolLayout = TAGSMITH_LAYOUT,
) -> PruneReport:
    """Judge *album*'s run folders, then the tag half's fix records; remove the unneeded.

    One hold of the album lock covers both. An album with no run folder has nothing to
    prune, and nothing is created. The fix folder is listed before any run goes, so one
    that cannot be listed stops the prune while there is still nothing to report.
    """
    delete = chosen_delete() if delete is None else delete
    ak_run_folders.refuse_linked_run_folder(album, layout)
    if ak_run_folders.run_parent(album, layout) is None:
        return PruneReport((), dry_run)
    with album_lock(album, layout, acquire=acquire_lock):
        tag_half = layout.run_folder_name == TAGSMITH_LAYOUT.run_folder_name
        records = ts_fix_records.record_dirs(album) if tag_half else ()
        runs = ak_prune.prune_album(
            album,
            layout=layout,
            dry_run=dry_run,
            acquire_lock=_already_held,
            inspect=_inspect_run,
            delete=delete,
        )
        # Only a dry run goes by the verdicts: a real one may have failed to remove a run.
        would_go = (r.verdict.name for r in runs.rows if dry_run and r.verdict.removes)
        fixes = ts_fix_records.prune_records(
            album,
            records,
            going=frozenset(would_go),
            dry_run=dry_run,
            acquire_lock=acquire_lock,
            delete=delete,
        )
    return PruneReport(runs.rows, dry_run, fixes)
