"""The cross-half undo check: refuse an undo while the other half holds a newer run.

Each half restores the whole raw tag section on undo, so undoing a run while the other
half holds a later run that is not undone would silently revert that later run. Both
halves call `refuse_if_peer_newer` before they undo.

`is_fully_undone` is the one reading of "undone" both the refusal and the undo state
(`ts_undo_state`) use, so the two can never disagree.

This lives beside `ts_layout` rather than in it: reading a peer run's state needs
`ts_manifest`, which imports `ts_layout` through `ts_records`.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_files
import ak_run_folders
import ts_inflate
import ts_manifest
from ak_layout import ToolLayout
from ts_errors import ManifestSchemaError, PeerRunNewerError
from ts_records import RunState

#: The art half's sidecar record in its run folder (`ta_layout.SIDECAR_RECORD`). Named
#: here, not imported, so the album half never imports the art half's code.
SIDECAR_RECORD: Final = "sidecar.json"
#: Largest sidecar record read; a bigger one is unreadable, so its run stays pending.
#: The art half reads the record with its image cap (`ta_types.IMAGE_LIMIT_BYTES`,
#: which is this value), so both halves read exactly the same records.
MAX_SIDECAR_RECORD_BYTES: Final = ts_inflate.MAX_PICTURE_BYTES
#: The sidecar record's schema this reader knows; any other reads as not undone.
SIDECAR_RECORD_SCHEMA: Final = 1
#: Hidden folder under an album holding health undo metadata (`th_genres_io`).
HEALTH_DIR_NAME: Final = ".tagsmith-health"
#: Subdirectory holding genre backup runs (`th_genres_io`).
GENRES_SUBDIR_NAME: Final = "genres"
#: Upper bound on a genre manifest read without following links.
GENRE_MANIFEST_MAX_BYTES: Final = 16 * 1024 * 1024


def _tracks_undone(run_dir: Path) -> bool:
    """Whether *run_dir*'s manifest leaves no track to revert; an unreadable one does.

    The state alone is not enough: undo marks the run undone only when it records a
    track, so a run whose tracks were all clean or already undone keeps its old state.
    A manifest that cannot be read cannot show the run was undone, so it blocks.
    """
    try:
        manifest = ts_manifest.read_manifest(run_dir)
    except (ManifestSchemaError, OSError):
        return False
    if manifest.state is RunState.UNDONE:
        return True
    return all(track.undone or track.before is None for track in manifest.tracks)


def _known_schema(schema: object) -> bool:
    """Whether *schema* is the integer 1; JSON's ``true`` and ``1.0`` are not."""
    return type(schema) is int and schema == SIDECAR_RECORD_SCHEMA


# fuzz-target
def sidecar_record_undone(data: bytes) -> bool:
    """Whether the sidecar record *data* marks every entry undone (`true`, not truthy).

    The art half writes ``{"schema": 1, "entries": [{..., "undone": bool}]}``. Any
    other shape, a ``schema`` other than the integer 1, a missing or non-list
    ``entries``, or an ``undone`` that is not the boolean true, reads as not undone,
    so a record that cannot be read blocks.
    """
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        # ValueError covers bad JSON and bad UTF-8; RecursionError a deep nesting.
        return False
    if not isinstance(doc, dict) or not _known_schema(doc.get("schema")):
        return False
    entries = doc.get("entries")
    if not isinstance(entries, list):
        return False
    return all(
        isinstance(entry, dict) and entry.get("undone") is True for entry in entries
    )


def _sidecar_undone(run_dir: Path) -> bool:
    """Whether *run_dir*'s sidecar record, if any, leaves no sidecar to revert.

    A run that wrote no record touched no sidecar. The record is never read through
    a link, and one that cannot be read, or is too big, blocks.
    """
    try:
        data = ak_files.read_regular(
            run_dir / SIDECAR_RECORD, MAX_SIDECAR_RECORD_BYTES + 1, follow=False
        )
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return len(data) <= MAX_SIDECAR_RECORD_BYTES and sidecar_record_undone(data)


def is_fully_undone(run_dir: Path) -> bool:
    """Whether run *run_dir* has nothing left to revert, in its tracks or its sidecar.

    True when the manifest's state is `undone` or every track is undone or was left
    clean (no backup), and, when the run holds a sidecar record (art runs), every
    entry in it is undone: an art undo cut short marks its tracks undone but leaves
    the sidecars for the retry. Anything unreadable counts as not undone.
    """
    return _tracks_undone(run_dir) and _sidecar_undone(run_dir)


def newer_peer_runs(album: Path, run_id: str, peer: ToolLayout) -> tuple[str, ...]:
    """Ids of *peer*'s runs under *album* newer than *run_id* and not undone.

    Oldest first. Run ids order as `ak_run_folders.run_order` orders them (start time,
    then numeric suffix), the same order across both halves because both make ids with
    the kit's format. An unreadable *run_id* has no order, so nothing is newer. A run
    that `is_fully_undone` has nothing left to revert, so it is passed over.

    A peer run folder that is a symbolic link or junction is ignored, never followed:
    neither half ever writes a run through a linked folder (each refuses one), so it
    holds no run of this album's, and following it would read outside the album.
    """
    mine = ak_run_folders.run_order(run_id)
    if mine is None:
        return ()
    orders = {
        rid: order
        for rid in ak_run_folders.run_ids(album, peer)
        if (order := ak_run_folders.run_order(rid)) is not None
    }
    newer = (
        rid
        for rid, order in orders.items()
        if order > mine
        and not is_fully_undone(ak_run_folders.run_folder(album, rid, peer))
    )
    return tuple(sorted(newer, key=orders.__getitem__))


def is_genre_run_undone(run_dir: Path) -> bool:
    """Return True only when *run_dir*'s genre manifest explicitly marks it undone."""
    try:
        raw = ak_files.read_regular(
            run_dir / ak_run_folders.MANIFEST_NAME,
            GENRE_MANIFEST_MAX_BYTES,
            follow=False,
        )
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError):
        return False
    return isinstance(doc, dict) and doc.get("state") == "undone"


def newer_genre_runs(album: Path, run_id: str) -> tuple[str, ...]:
    """Ids of health genre runs under *album* newer than *run_id* and not undone."""
    mine = ak_run_folders.run_order(run_id)
    if mine is None:
        return ()
    health_dir = album / HEALTH_DIR_NAME
    genres_dir = health_dir / GENRES_SUBDIR_NAME
    if ak_run_folders.is_link_or_junction(
        health_dir
    ) or ak_run_folders.is_link_or_junction(genres_dir):
        return ()
    if not genres_dir.is_dir():
        return ()
    orders: dict[str, tuple[str, int]] = {}
    for entry in genres_dir.iterdir():
        if ak_run_folders.is_link_or_junction(entry) or not entry.is_dir():
            continue
        order = ak_run_folders.run_order(entry.name)
        if (
            order is not None
            and order > mine
            and ak_run_folders.manifest_present(entry)
            and not is_genre_run_undone(entry)
        ):
            orders[entry.name] = order
    return tuple(sorted(orders, key=orders.__getitem__))


def refuse_if_peer_newer(
    album: Path,
    run_id: str,
    peer: ToolLayout,
    *other_peers: ToolLayout,
    include_genres: bool = False,
) -> None:
    """Raise `PeerRunNewerError` naming any peer's runs newer than *run_id*."""
    messages = [
        f"run(s) in {layout.run_folder_name}: {', '.join(newer)}"
        for layout in (peer, *other_peers)
        if (newer := newer_peer_runs(album, run_id, layout))
    ]
    if include_genres and (newer_genres := newer_genre_runs(album, run_id)):
        messages.append(
            f"run(s) in {HEALTH_DIR_NAME}/{GENRES_SUBDIR_NAME}: "
            f"{', '.join(newer_genres)}"
        )
    if messages:
        raise PeerRunNewerError(
            f"run {run_id} is older than {'; '.join(messages)}; undo those first"
        )
