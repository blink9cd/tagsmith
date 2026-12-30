"""The fix record: `.tagsmith/fix/<run id>/record.json`, tying one fix's two halves together.

Each half keeps its own run and manifest, which is what undo reads; this record holds no
backup, only pointers (the runs the steps made), each track's verdict in each half, and
what the runs did (`tf_media`), so a reader can follow a fix as it goes. It is created
before the first step and rewritten atomically after each (`ak_files.write_confirmed`,
as the manifests are).

The ``fix`` folder sits inside the tag half's run folder but is no run id, so run
listings, undo, and the peer check never see it (they match run ids whole). The tag
half's accept discards it and its prune removes a record whose runs are gone, unless the
record's own lock says that its fix is still running (`ts_fix_records`).
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import tf_located  # noqa: F401 - puts both halves and the shared libraries on sys.path
import ak_files
import ak_run_folders
import ak_summary
from ak_album import AcquireLock, HeldLock, LockHeldError
from ak_layout import ToolLayout
from ak_run_folders import RunFolderLinkError
from ts_fix_records import fix_parent
from ts_layout import (
    FIX_FOLDER_NAME,
    FIX_LOCK_NAME,
    FIX_RECORD_NAME,
    TAGSMITH_LAYOUT,
)
from ts_records import MediaPair

#: The record's schema, the one this writer knows.
SCHEMA: Final = 1
#: The folder inside the tag half's run folder that holds every fix record.
FIX_FOLDER: Final = FIX_FOLDER_NAME
#: The record's file name inside its run folder.
RECORD_NAME: Final = FIX_RECORD_NAME
#: A track's verdict in a half that never reached it.
NOT_REACHED: Final = ak_summary.NOT_REACHED
#: The verdict words, least notable first: a track's outcome is the more notable half.
_ORDER: Final = (NOT_REACHED, "unchanged", "changed", "error")
#: Indent of the record's JSON, as the manifests are written.
_JSON_INDENT: Final = 2


@dataclass(frozen=True)
class FixTrack:
    """One track's verdicts: in the tag half, in the art half, and the more notable.

    *changes* are both halves' plain-English lines, tags first. A track can have some
    and be unchanged (a refused rename is noted), so they are no verdict. *error* is
    the track's error text when either half failed on it (None otherwise); when both
    halves failed on the same track, it joins them as ``tags: <t>; art: <a>``.
    """

    path: str
    tags: str
    art: str
    outcome: str
    changes: tuple[str, ...] = ()
    error: str | None = None


@dataclass(frozen=True)
class FixRecord:
    """The whole record: the runs the steps made, find's and the square's word, tracks.

    *tags_run* and *art_run* are None when a step changed nothing. *find* and *square*
    are `NOT_REACHED` until their step is decided, then the step's word, or None for
    a square step with nothing to say (a square cover, or none).

    *notes* are the changes that touch no one track. *step_errors* holds any whole-step
    failure as ``<step>: <message>``. *off_square_text* is how far the cover is from
    square after the art step, None until then and for a square cover or none. *media*
    names the cover's pictures before and after the art run, beside the record: None
    when none were recorded, while a pair's None side had no cover.
    """

    schema: int = SCHEMA
    tags_run: str | None = None
    art_run: str | None = None
    find: str | None = NOT_REACHED
    square: str | None = NOT_REACHED
    notes: tuple[str, ...] = ()
    step_errors: tuple[str, ...] = ()
    off_square_text: str | None = None
    media: MediaPair | None = None
    tracks: tuple[FixTrack, ...] = ()


def combine_track_errors(tags: str | None, art: str | None) -> str | None:
    """Combine per-half track errors; prefix both halves only when both failed."""
    if tags and art:
        return f"tags: {tags}; art: {art}"
    return tags or art or None


def with_half_error(existing: str | None, half: str, error: str | None) -> str | None:
    """Merge *half*'s track *error* into *existing* (the tag step runs before art)."""
    if half == "tags":
        return error or None
    return combine_track_errors(existing, error)


def more_notable(tags: str, art: str) -> str:
    """The more notable of two verdicts: an error over a change over unchanged.

    A word this module does not rank (no half reports one) counts as not reached.
    """
    rank = {word: index for index, word in enumerate(_ORDER)}
    return max(tags, art, key=lambda word: rank.get(word, 0))


def fix_track(path: str, tags: str, art: str, *, error: str | None = None) -> FixTrack:
    """The track *path* with its two verdicts, their more notable one, and any error."""
    return FixTrack(path, tags, art, more_notable(tags, art), error=error)


def initial_record(paths: Sequence[str]) -> FixRecord:
    """The record before any step: every track not reached in either half."""
    return FixRecord(
        tracks=tuple(fix_track(path, NOT_REACHED, NOT_REACHED) for path in paths)
    )


def new_run(album: Path, layout: ToolLayout, before: frozenset[str]) -> str | None:
    """The newest run of *layout* under *album* not in *before*, or None."""
    made = ak_run_folders.run_ids(album, layout) - before
    # Only run ids are listed, so each has an order; the fallback is never used.
    return max(
        made, key=lambda rid: ak_run_folders.run_order(rid) or ("", 0), default=None
    )


def record_folder(run_dir: Path) -> str:
    """The fix record's folder relative to the album, as its ``record:`` line names it."""
    return f"{TAGSMITH_LAYOUT.run_folder_name}/{FIX_FOLDER}/{run_dir.name}/"


def start_record(album: Path, run_id: str, paths: Sequence[str]) -> Path:
    """Create *album*'s new fix record folder under *run_id*, write it, and return it.

    The folder is made with `ak_run_folders.make_exclusive_dir`, so a second fix in the
    same second gets the next suffix. A linked run folder, lock, or fix folder is
    refused before anything is created through it, as `refuse_linked_run_folder` does.
    """
    ak_run_folders.refuse_linked_run_folder(album, TAGSMITH_LAYOUT)
    parent = fix_parent(album)
    if ak_run_folders.is_link_or_junction(parent):
        raise RunFolderLinkError(
            f"{parent} is a symbolic link or junction; the fix records must be "
            "inside the album"
        )
    parent.mkdir(parents=True, exist_ok=True)
    run_dir = ak_run_folders.make_exclusive_dir(parent, run_id)
    write_record(run_dir, initial_record(paths))
    return run_dir


def start_running(
    album: Path, run_id: str, paths: Sequence[str], acquire_lock: AcquireLock
) -> tuple[Path, HeldLock]:
    """`start_record`, and the new record's own lock, which the fix holds until it ends.

    The caller holds the album lock, as accept and prune do when they try this one, so
    neither ever finds the record without its lock.
    """
    run_dir = start_record(album, run_id, paths)
    path = run_dir / FIX_LOCK_NAME
    lock = acquire_lock(path)
    if lock is None:
        raise LockHeldError(f"{path} is held by another process")
    return run_dir, lock


def _track_dict(track: FixTrack) -> dict[str, object]:
    """*track* as its JSON object; ``error`` is omitted when None."""
    data: dict[str, object] = {
        "path": track.path,
        "tags": track.tags,
        "art": track.art,
        "outcome": track.outcome,
        "changes": list(track.changes),
    }
    if track.error is not None:
        data["error"] = track.error
    return data


def record_dict(record: FixRecord) -> dict[str, object]:
    """*record* as its JSON object, omitting a track's ``error`` when None."""
    data: dict[str, object] = dataclasses.asdict(record)
    data["tracks"] = [_track_dict(track) for track in record.tracks]
    return data


def _req_str(raw: Mapping[str, object], key: str) -> str:
    """Return required string field *key* from *raw* or raise `ValueError`."""
    value = raw.get(key)
    if not isinstance(value, str):
        raise ValueError(f"fix record field {key!r} must be a string")
    return value


def _opt_str(
    raw: Mapping[str, object], key: str, default: str | None = None
) -> str | None:
    """Return optional string field *key* from *raw* or raise `ValueError`."""
    value = raw.get(key, default)
    if value is not None and not isinstance(value, str):
        raise ValueError(f"fix record field {key!r} must be a string or null")
    return value


def _str_tuple(raw: Mapping[str, object], key: str) -> tuple[str, ...]:
    """Return optional list-of-strings field *key* from *raw* or raise `ValueError`."""
    value = raw.get(key, ())
    if not isinstance(value, (list, tuple)) or not all(
        isinstance(item, str) for item in value
    ):
        raise ValueError(f"fix record field {key!r} must be a list of strings")
    return tuple(value)


def _media_from_dict(raw: object) -> MediaPair | None:
    """One `MediaPair` from its JSON object, or None when absent."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError("fix record field 'media' must be an object or null")
    return MediaPair(before=_opt_str(raw, "before"), after=_opt_str(raw, "after"))


def _track_from_dict(raw: object) -> FixTrack:
    """One `FixTrack` from its JSON object; absent ``changes`` or ``error`` default."""
    if not isinstance(raw, Mapping):
        raise ValueError("each fix record track must be an object")
    return FixTrack(
        path=_req_str(raw, "path"),
        tags=_req_str(raw, "tags"),
        art=_req_str(raw, "art"),
        outcome=_req_str(raw, "outcome"),
        changes=_str_tuple(raw, "changes"),
        error=_opt_str(raw, "error"),
    )


def record_from_dict(doc: Mapping[str, object]) -> FixRecord:
    """Parse a `FixRecord` from a decoded ``record.json`` mapping.

    Older schema-1 records lacking ``error`` or ``step_errors`` default cleanly.
    """
    raw_schema = doc.get("schema", SCHEMA)
    if type(raw_schema) is not int or raw_schema != SCHEMA:
        raise ValueError(f"unsupported fix record schema: {raw_schema!r}")
    raw_tracks = doc.get("tracks", ())
    if not isinstance(raw_tracks, (list, tuple)):
        raise ValueError("fix record field 'tracks' must be a list")
    return FixRecord(
        schema=raw_schema,
        tags_run=_opt_str(doc, "tags_run"),
        art_run=_opt_str(doc, "art_run"),
        find=_opt_str(doc, "find", NOT_REACHED),
        square=_opt_str(doc, "square", NOT_REACHED),
        notes=_str_tuple(doc, "notes"),
        step_errors=_str_tuple(doc, "step_errors"),
        off_square_text=_opt_str(doc, "off_square_text"),
        media=_media_from_dict(doc.get("media")),
        tracks=tuple(_track_from_dict(item) for item in raw_tracks),
    )


def record_bytes(record: FixRecord) -> bytes:
    """*record* as the UTF-8 JSON the file holds, ending with a newline."""
    text = json.dumps(record_dict(record), indent=_JSON_INDENT, ensure_ascii=False)
    return f"{text}\n".encode()


def write_record(run_dir: Path, record: FixRecord) -> None:
    """Replace *run_dir*'s record with *record* atomically, confirmed by reading back."""
    ak_files.write_confirmed(run_dir / RECORD_NAME, record_bytes(record))
