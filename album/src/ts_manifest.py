"""Strict JSON manifest codec for tagsmith run folders.

Encodes and decodes `Manifest` (schema 1; Entry 1B's optional `renamed_to` and
`consistency_changes` read as absent from Entry 1A files, and Entry 6's `changes`,
`notes`, `media`, and `undo_media` from any older one) using `ak_manifest_fields`
for untrusted JSON validation and `ak_files` for atomic confirmed writes and
symlink-safe bounded reads.
Any malformed shape, unknown schema, path traversal, or size-cap violation raises
`ManifestSchemaError`.
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path, PurePosixPath
from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_files
from ak_manifest_fields import (
    Fields,
    malformed,
    member,
    number_value,
    relative_path,
    text_value,
)
from ts_errors import ManifestSchemaError
from ts_records import (
    MANIFEST_NAME,
    MANIFEST_SCHEMA,
    CharChange,
    Manifest,
    ManifestTrack,
    MediaPair,
    OutcomeStatus,
    RunState,
    TrackBefore,
    TrackOutcome,
    is_mp3_name,
)

#: Largest manifest accepted on read; oversized files are refused unread past this cap.
MAX_MANIFEST_BYTES: Final = 16 * 1024 * 1024
#: Indentation for human-readable manifest JSON.
_INDENT: Final = 2
#: Expected album root marker inside every manifest.
_ALBUM: Final = "."
#: Manifest keys left out of the file when unset.
_OMITTED_WHEN_UNSET: Final = ("media", "undo_media")
#: Lowercase 64-hex-digit SHA-256 digest pattern.
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
#: Filesystem read errors mapped to `ManifestSchemaError` by `read_manifest`.
_REFUSED_READS: Final = (
    ak_files.OutsideRunFolderError,
    ak_files.NotRegularFileError,
)


def manifest_bytes(manifest: Manifest) -> bytes:
    """Serialize *manifest* as indented, ASCII-escaped UTF-8 JSON bytes."""
    document = dataclasses.asdict(manifest)
    for key in _OMITTED_WHEN_UNSET:
        if document[key] is None:
            del document[key]
    return (json.dumps(document, indent=_INDENT, ensure_ascii=True) + "\n").encode(
        "utf-8"
    )


def _sha256(value: object, where: str) -> str:
    """Validate *value* as a 64-character lowercase hex SHA-256 digest."""
    digest = text_value(value, where)
    if not _SHA256.fullmatch(digest):
        raise malformed(where, "a SHA-256 in lowercase hex")
    return digest


def _non_negative(value: object, where: str) -> int:
    """Validate *value* as a non-negative integer."""
    count = number_value(value, where)
    if count < 0:
        raise malformed(where, "a non-negative integer")
    return count


def _mp3_path(value: object, where: str) -> str:
    """Validate *value* as an album-relative POSIX path to an MP3."""
    text = relative_path(value, where)
    if not is_mp3_name(text):
        raise malformed(where, "a path to an MP3")
    return text


def _before(value: object, where: str) -> TrackBefore:
    """Decode and validate one track's `before` backup metadata block."""
    fields = Fields(value, where)
    head_len = _non_negative(fields.value("head_len"), fields.at("head_len"))
    tail_len = _non_negative(fields.value("tail_len"), fields.at("tail_len"))
    head_backup = fields.optional("head_backup", relative_path)
    tail_backup = fields.optional("tail_backup", relative_path)
    if (head_len > 0) != (head_backup is not None):
        raise malformed(where, "consistent head_len and head_backup")
    if (tail_len > 0) != (tail_backup is not None):
        raise malformed(where, "consistent tail_len and tail_backup")
    return TrackBefore(
        file_sha256_before=_sha256(
            fields.value("file_sha256_before"), fields.at("file_sha256_before")
        ),
        audio_sha256=_sha256(fields.value("audio_sha256"), fields.at("audio_sha256")),
        head_len=head_len,
        tail_len=tail_len,
        head_backup=head_backup,
        tail_backup=tail_backup,
    )


def _char_change(value: object, where: str) -> CharChange:
    """Decode one `CharChange` entry."""
    fields = Fields(value, where)
    return CharChange(
        frame_key=fields.text("frame_key"),
        before=fields.text("before"),
        after=fields.text("after"),
    )


def _later_texts(fields: Fields, key: str) -> tuple[str, ...]:
    """Decode the list of strings *key*, empty in manifests written before it existed."""
    return fields.each(key, text_value) if fields.has(key) else ()


def _media_pair(value: object, where: str) -> MediaPair:
    """Decode one `MediaPair`: two run-folder-relative paths, each null for no cover."""
    fields = Fields(value, where)
    return MediaPair(
        before=fields.optional("before", relative_path),
        after=fields.optional("after", relative_path),
    )


def _after(value: object, where: str) -> TrackOutcome:
    """Decode one track's `after` outcome block."""
    fields = Fields(value, where)
    return TrackOutcome(
        status=member(OutcomeStatus)(fields.value("status"), fields.at("status")),
        removed_frames=fields.each("removed_frames", text_value),
        char_changes=fields.each("char_changes", _char_change),
        error=fields.optional("error", text_value),
        consistency_changes=_later_texts(fields, "consistency_changes"),
        changes=_later_texts(fields, "changes"),
    )


def _renamed_to(fields: Fields, path: str) -> str | None:
    """Decode an optional `renamed_to`: an MP3 beside *path*, absent in 1A manifests."""
    renamed = fields.later("renamed_to", _mp3_path)
    if (
        renamed is not None
        and PurePosixPath(renamed).parent != PurePosixPath(path).parent
    ):
        raise malformed(fields.at("renamed_to"), "a path in the track's own folder")
    return renamed


def _track(value: object, where: str) -> ManifestTrack:
    """Decode one `ManifestTrack` entry."""
    fields = Fields(value, where)
    path = _mp3_path(fields.value("path"), fields.at("path"))
    return ManifestTrack(
        path=path,
        before=fields.optional("before", _before),
        after=fields.optional("after", _after),
        undone=fields.flag("undone"),
        renamed_to=_renamed_to(fields, path),
    )


def _tracks(fields: Fields) -> tuple[ManifestTrack, ...]:
    """Decode the manifest's `tracks` list, rejecting duplicate track paths."""
    tracks = fields.each("tracks", _track)
    seen: set[str] = set()
    for track in tracks:
        if track.path in seen:
            raise ManifestSchemaError(
                f"malformed manifest: {track.path!r} is listed more than once"
            )
        seen.add(track.path)
    return tracks


def _decode_json(data: bytes) -> object:
    """Decode UTF-8 JSON bytes or raise `ManifestSchemaError`."""
    try:
        return json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise ManifestSchemaError(f"malformed manifest: {error}") from error


def parse_manifest(data: bytes) -> Manifest:
    """Parse raw JSON *data* into a validated `Manifest` or raise `ManifestSchemaError`."""
    fields = Fields(_decode_json(data), "manifest")
    schema = fields.value("schema")
    if type(schema) is not int or schema != MANIFEST_SCHEMA:
        raise ManifestSchemaError(f"unknown manifest schema: {schema!r}")
    if fields.text("album") != _ALBUM:
        raise malformed(fields.at("album"), f"{_ALBUM!r}")
    run_id = fields.text("run_id")
    if not run_id:
        raise malformed(fields.at("run_id"), "a non-empty string")
    return Manifest(
        run_id=run_id,
        state=member(RunState)(fields.value("state"), fields.at("state")),
        rules_digest=_sha256(fields.value("rules_digest"), fields.at("rules_digest")),
        tracks=_tracks(fields),
        notes=_later_texts(fields, "notes"),
        media=fields.later("media", _media_pair),
        undo_media=fields.later("undo_media", _media_pair),
    )


def write_manifest(run_dir: Path, manifest: Manifest) -> None:
    """Atomically write *manifest* to *run_dir*/``manifest.json`` and verify read-back."""
    ak_files.write_confirmed(run_dir / MANIFEST_NAME, manifest_bytes(manifest))


def read_manifest(run_dir: Path) -> Manifest:
    """Read and validate *run_dir*/``manifest.json``, refusing links and oversized files."""
    try:
        path = ak_files.inside_run_folder(run_dir, MANIFEST_NAME)
        data = ak_files.read_regular(path, MAX_MANIFEST_BYTES + 1)
    except _REFUSED_READS as error:
        raise ManifestSchemaError(f"malformed manifest: {error}") from error
    if len(data) > MAX_MANIFEST_BYTES:
        raise ManifestSchemaError(
            f"malformed manifest: too large, over {MAX_MANIFEST_BYTES} bytes"
        )
    return parse_manifest(data)
