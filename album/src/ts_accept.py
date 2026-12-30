"""Accept judge and archival over `ak_accept` for tagsmith album run folders.

Refuses if unfinished runs (`RunState.BACKED_UP`), unreadable/missing manifests, unknown
entries inside ``.tagsmith/``, or a leftover ``.tagsmith.accepting`` folder exist, or
while a `tagsmith fix` of the album is running.
Otherwise archives each run's ``manifest.json`` verbatim under
``$XDG_STATE_HOME/tagsmith/accepted/<utc>-<16hex>/`` and removes ``.tagsmith/``, the fix
records in it included (`ts_fix_records`).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_accept
import ak_files
import ak_run_folders
import ts_fix_records
import ts_manifest
from ak_album import AcquireLock, album_lock
from ak_errors import AlbumKitError
from ak_layout import ToolLayout
from ts_layout import TAGSMITH_LAYOUT
from ts_records import MANIFEST_NAME, RunState


@dataclass(frozen=True)
class AcceptReport:
    """Result of judging and optionally accepting an album's `.tagsmith/` folder."""

    found: bool
    dry_run: bool
    runs: tuple[str, ...]
    refusals: tuple[str, ...]
    discarded: tuple[str, ...] = ()
    records_dir: Path | None = None
    error: str | None = None

    @property
    def refused(self) -> bool:
        """True when at least one refusal prevented accepting the album."""
        return bool(self.refusals)

    @property
    def ok(self) -> bool:
        """True when accept succeeded (or had nothing to do) with no refusals or error."""
        return not self.refused and self.error is None


def _inspect_run_entry(
    entry: Path,
) -> tuple[ak_accept.RunRecord | None, str | None]:
    """Validate one run-id directory inside `.tagsmith/`; return ``(record, refusal)``."""
    if not ak_run_folders.manifest_present(entry):
        return None, f"{entry.name}: unfinished backup (missing {MANIFEST_NAME})"
    try:
        path = ak_files.inside_run_folder(entry, MANIFEST_NAME)
        raw = ak_files.read_regular(path, ts_manifest.MAX_MANIFEST_BYTES + 1)
        if len(raw) > ts_manifest.MAX_MANIFEST_BYTES:
            return None, f"{entry.name}: manifest exceeds size limit"
        manifest = ts_manifest.parse_manifest(raw)
    except (AlbumKitError, OSError) as error:
        return None, f"{entry.name}: unreadable manifest ({error})"
    if manifest.run_id != entry.name:
        return (
            None,
            f"{entry.name}: manifest run_id {manifest.run_id!r} does not match folder name",
        )
    if manifest.state is RunState.BACKED_UP:
        return None, f"{entry.name}: unfinished run (state={manifest.state.value})"
    return ak_accept.RunRecord(run_id=manifest.run_id, manifest_bytes=raw), None


def _judge_parent(
    album: Path, parent: Path, layout: ToolLayout, acquire_lock: AcquireLock
) -> tuple[tuple[ak_accept.RunRecord, ...], tuple[str, ...], tuple[str, ...]]:
    """Inspect *layout*'s run folder and its `.accepting` sibling for accept readiness.

    Returns ``(records, refusals, discarded)``: entries named in
    `ToolLayout.ignored_entries` are not judged, and are listed as discarded because
    the accept deletes them with the folder. So is the tag half's fix folder, once
    `ts_fix_records.accept_refusals` finds nothing against it.
    """
    records: list[ak_accept.RunRecord] = []
    refusals: list[str] = []
    discarded: list[str] = []

    accepting = album / f"{layout.run_folder_name}{ak_accept.ACCEPTING_SUFFIX}"
    ak_accept.refuse_unsafe_accepting(accepting)
    if os.path.lexists(accepting):
        refusals.append(f"{accepting.name}: leftover from an earlier accept")

    entries = sorted(parent.iterdir(), key=lambda item: item.name)
    for entry in entries:
        if entry.name == layout.lock_name and not layout.shares_lock:
            continue
        if entry.name in layout.ignored_entries:
            discarded.append(entry.name)
            continue
        if ts_fix_records.holds_fix_records(entry, layout):
            refused = ts_fix_records.accept_refusals(entry, acquire_lock)
            refusals.extend(refused)
            discarded.extend(() if refused else (entry.name,))
            continue
        if ak_run_folders.is_link_or_junction(entry) or not entry.is_dir():
            refusals.append(f"{entry.name}: unknown entry inside {parent.name}")
            continue
        if ak_run_folders.run_order(entry.name) is None:
            refusals.append(f"{entry.name}: unknown directory inside {parent.name}")
            continue
        record, refusal = _inspect_run_entry(entry)
        if refusal is not None:
            refusals.append(refusal)
        else:
            assert record is not None  # guaranteed when refusal is None
            records.append(record)

    records.sort(key=lambda r: ak_run_folders.run_order(r.run_id) or ("", 0))
    return tuple(records), tuple(refusals), tuple(discarded)


def accept_album(
    album: Path,
    *,
    dry_run: bool,
    acquire_lock: AcquireLock,
    environ: Mapping[str, str],
    now: datetime,
    delete: ak_accept.Delete | None = None,
    layout: ToolLayout = TAGSMITH_LAYOUT,
) -> AcceptReport:
    """Judge *album*'s run folder under *layout*, archive manifests, and remove backups."""
    ak_run_folders.refuse_linked_run_folder(album, layout)
    accepting = album / f"{layout.run_folder_name}{ak_accept.ACCEPTING_SUFFIX}"
    ak_accept.refuse_unsafe_accepting(accepting)
    parent = ak_run_folders.run_parent(album, layout)
    if parent is None:
        if not os.path.lexists(accepting):
            return AcceptReport(found=False, dry_run=dry_run, runs=(), refusals=())
        error = (
            None if dry_run else ak_accept.finish_leftover(album, layout, delete=delete)
        )
        return AcceptReport(
            found=True, dry_run=dry_run, runs=(), refusals=(), error=error
        )

    decided: os.stat_result | None = None
    records_dir: Path | None = None
    remove_error: str | None = None

    with album_lock(album, layout, acquire=acquire_lock):
        records, refusals, discarded = _judge_parent(
            album, parent, layout, acquire_lock
        )
        run_ids = tuple(record.run_id for record in records)
        if refusals or dry_run:
            return AcceptReport(
                found=True,
                dry_run=dry_run,
                runs=run_ids,
                refusals=refusals,
                discarded=discarded,
            )
        root = ak_accept.records_root(layout, environ)
        records_dir = ak_accept.make_records_folder(root, album, now)
        ak_accept.write_records(records_dir, album, records)
        decided = os.lstat(parent)
        remove_error = ak_accept.remove_run_folder(album, layout, delete=delete)

    if (
        remove_error is None
        and decided is not None
        and not ak_accept.RENAMES_HELD_FOLDERS
    ):
        remove_error = ak_accept.drop_lock_folder(album, layout, decided)

    return AcceptReport(
        found=True,
        dry_run=False,
        runs=run_ids,
        refusals=(),
        discarded=discarded if remove_error is None else (),
        records_dir=records_dir,
        error=remove_error,
    )
