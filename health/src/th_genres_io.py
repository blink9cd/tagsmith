"""Atomic `TCON` rewrite, raw tag-section backup, and lossless restore for `th_genres`.

Splits the file-mutating and backup/manifest I/O out of `th_genres` so each module stays
compact and focused. Every write goes through a temp file beside the target track, checks
that the MP3 audio stream SHA-256 is unchanged, persists the manifest with both
``file_sha256_before`` and ``file_sha256_after`` *before* `os.replace`, and fsyncs the
containing folder.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path, PurePosixPath
from typing import Final

from mutagen.id3 import ID3, TCON, ID3NoHeaderError

import th_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ak_files  # noqa: E402 - import follows th_located bootstrap
import ak_run_folders  # noqa: E402 - import follows th_located bootstrap
import ts_tag_slice  # noqa: E402 - import follows th_located bootstrap

#: Hidden directory under an album holding health undo metadata.
HEALTH_DIR_NAME: Final[str] = ".tagsmith-health"
#: Subdirectory for genre backup runs.
GENRES_SUBDIR_NAME: Final[str] = "genres"
#: Manifest filename inside each genre backup run directory.
MANIFEST_NAME: Final[str] = "manifest.json"
#: Subdirectory inside a genre backup run directory holding raw tag snapshots.
_TAGS_DIR: Final[str] = "tags"
#: Bytes reserved after a backup stem for `.id3v2` / `.tail` suffixes.
_ENDING_RESERVE: Final[int] = 16
#: Temporary splice/copy file overhead matching `ts_undo`.
_TEMP_EXTRA: Final[int] = 38
#: Streaming copy chunk size (64 KiB).
_COPY_CHUNK: Final[int] = 65536
#: Upper bound on `manifest.json` size read without following symlinks (16 MiB).
_MANIFEST_MAX_BYTES: Final[int] = 16 * 1024 * 1024
#: Upper bound on raw head/tail backup reads without following symlinks (64 MiB).
_TAG_BACKUP_MAX_BYTES: Final[int] = 64 * 1024 * 1024
#: ID3v2 minor version constants.
_ID3V2_3_MINOR: Final[int] = 3
_ID3V2_4_MINOR: Final[int] = 4
#: ID3 text encoding constants.
_ENCODING_LATIN1: Final[int] = 0
_ENCODING_UTF8: Final[int] = 3


def genres_root(album: Path) -> Path:
    """Return `<album>/.tagsmith-health/genres`, refusing symlinks along the way."""
    health_dir = album / HEALTH_DIR_NAME
    genres_dir = health_dir / GENRES_SUBDIR_NAME
    for candidate in (health_dir, genres_dir):
        if ak_run_folders.is_link_or_junction(candidate):
            raise ak_run_folders.RunFolderLinkError(
                f"refusing symlinked health state path: {candidate}"
            )
    return genres_dir


def _export_stem(rel_path: str) -> str:
    """Build a filesystem-safe relative backup stem for *rel_path*."""
    stem = PurePosixPath(rel_path).with_suffix("")
    short = ak_files.fit_name(stem.name, "", _ENDING_RESERVE)
    return stem.with_name(short).as_posix()


def _temp_beside(target: Path) -> Path:
    """Return a unique hidden temp path beside *target* within `NAME_MAX`."""
    short = ak_files.truncate_utf8(target.name, ak_files.NAME_MAX - _TEMP_EXTRA)
    return target.with_name(f".{short}.{uuid.uuid4().hex}.tmp")


def _copy_regular(source: Path, target: Path) -> None:
    """Copy regular file *source* to *target* in bounded chunks without following links."""
    with ak_files.open_regular(source, "rb") as src, open(target, "wb") as dst:
        while chunk := src.read(_COPY_CHUNK):
            dst.write(chunk)


def _fsync_file(path: Path) -> None:
    """Flush *path* bytes to disk before atomic replacement."""
    with ak_files.open_regular(path, "r+b") as handle:
        os.fsync(handle.fileno())


def _can_encode_latin1(values: Sequence[str]) -> bool:
    """Return True when every string in *values* is representable in Latin-1."""
    try:
        for item in values:
            item.encode("latin-1")
    except UnicodeEncodeError:
        return False
    return True


def backup_track_tags(
    run_dir: Path, album: Path, track: Path, taken: set[str]
) -> dict[str, object]:
    """Snapshot raw head/tail bytes of *track* into *run_dir* and return its record."""
    rel = track.relative_to(album).as_posix()
    stem = _export_stem(rel)
    if stem in taken:
        raise FileExistsError(f"backup stem collision for {rel}: {stem!r}")
    taken.add(stem)

    sliced = ts_tag_slice.slice_mp3(track)
    head_len = sliced.head_end
    tail_len = sliced.file_size - sliced.tail_start

    head_backup: str | None = None
    if head_len > 0:
        head_backup = f"{_TAGS_DIR}/{stem}.id3v2"
        ak_files.write_confirmed(
            run_dir / head_backup, ts_tag_slice.read_head_bytes(track, sliced)
        )
    tail_backup: str | None = None
    if tail_len > 0:
        tail_backup = f"{_TAGS_DIR}/{stem}.tail"
        ak_files.write_confirmed(
            run_dir / tail_backup, ts_tag_slice.read_tail_bytes(track, sliced)
        )
    return {
        "path": rel,
        "file_sha256_before": sliced.file_sha256,
        "audio_sha256": sliced.audio_sha256,
        "head_len": head_len,
        "tail_len": tail_len,
        "head_backup": head_backup,
        "tail_backup": tail_backup,
    }


def write_manifest(
    run_dir: Path, state: str, records: Sequence[dict[str, object]]
) -> None:
    """Atomically write *run_dir*'s `manifest.json` with *state* and *records*."""
    manifest = {
        "run_id": run_dir.name,
        "state": state,
        "tracks": list(records),
    }
    ak_files.write_confirmed(
        run_dir / MANIFEST_NAME,
        (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8"),
    )


def rewrite_tcon_atomic(
    track: Path,
    mapping: dict[str, str],
    *,
    expected_audio_sha: str | None = None,
    before_replace: Callable[[str], None] | None = None,
) -> str | None:
    """Rewrite mapped `TCON` entries on *track* atomically, returning `file_sha256_after`.

    Preserves ID3v2.3 vs ID3v2.4, promotes LATIN1 (`encoding=0`) to UTF-8 (`3`) when a
    mapped value is not Latin-1 encodable, verifies `audio_sha256` when supplied, calls
    *before_replace* with `file_sha256_after` before `os.replace`, and fsyncs the folder.
    Returns `None` without replacing *track* if no `TCON` frame is present.
    """
    temp_path = _temp_beside(track)
    try:
        _copy_regular(track, temp_path)
        try:
            tags = ID3(temp_path, translate=False, load_v1=False)
            v2_version = (
                _ID3V2_3_MINOR if tags.version[1] == _ID3V2_3_MINOR else _ID3V2_4_MINOR
            )
        except ID3NoHeaderError:
            try:
                tags = ID3(temp_path, translate=False, load_v1=True)
            except ID3NoHeaderError:
                temp_path.unlink(missing_ok=True)
                return None
            v2_version = _ID3V2_4_MINOR

        frame = tags.get("TCON")
        if frame is None or not frame.text:
            temp_path.unlink(missing_ok=True)
            return None
        current_values = [str(v) for v in frame.text]
        new_values = [mapping.get(val.strip(), val) for val in current_values]
        if new_values == current_values:
            temp_path.unlink(missing_ok=True)
            return None
        encoding = int(getattr(frame, "encoding", _ENCODING_UTF8))
        if encoding == _ENCODING_LATIN1 and not _can_encode_latin1(new_values):
            encoding = _ENCODING_UTF8
        tags["TCON"] = TCON(encoding=encoding, text=new_values)
        tags.save(temp_path, v2_version=v2_version)
        _fsync_file(temp_path)

        after_slice = ts_tag_slice.slice_mp3(temp_path)
        if (
            expected_audio_sha is not None
            and after_slice.audio_sha256 != expected_audio_sha
        ):
            raise ValueError(f"{track.name}: audio payload changed during TCON rewrite")
        if before_replace is not None:
            before_replace(after_slice.file_sha256)
        os.replace(temp_path, track)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    ak_files.sync_folder(track.parent)
    return after_slice.file_sha256


def newest_pending_run(root: Path) -> tuple[Path, dict[str, object]] | None:
    """Return `(run_dir, manifest)` for the newest applied genre run, or `None`.

    Raises `ValueError` if a newer run's `manifest.json` is unreadable or corrupt,
    rather than silently falling through to an older run.
    """
    candidates: list[tuple[tuple[str, int], Path]] = []
    for entry in root.iterdir():
        if ak_run_folders.is_link_or_junction(entry) or not entry.is_dir():
            continue
        order = ak_run_folders.run_order(entry.name)
        if order is not None:
            candidates.append((order, entry))
    candidates.sort(key=lambda item: item[0], reverse=True)

    for _order, run_dir in candidates:
        manifest_path = run_dir / MANIFEST_NAME
        if not manifest_path.exists() and not manifest_path.is_symlink():
            continue
        try:
            raw = ak_files.read_regular(
                manifest_path, _MANIFEST_MAX_BYTES, follow=False
            )
            doc = json.loads(raw.decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"corrupt genre run manifest in {run_dir.name}: {exc}"
            ) from exc
        if not isinstance(doc, dict):
            raise ValueError(
                f"corrupt genre run manifest in {run_dir.name}: expected JSON object"
            )
        if doc.get("state") == "applied":
            return run_dir, doc
    return None


def _read_backup_bytes(
    run_dir: Path, rel_backup: object, expected_len: int, label: str, track_rel: str
) -> bytes:
    """Read a head/tail backup without following symlinks and verify its exact length."""
    data = b""
    if rel_backup is not None:
        if not isinstance(rel_backup, str):
            raise ValueError(f"{track_rel}: invalid {label}_backup in manifest")
        data = ak_files.read_regular(
            ak_files.inside_run_folder(run_dir, rel_backup),
            _TAG_BACKUP_MAX_BYTES,
            follow=False,
        )
    if len(data) != expected_len:
        raise ValueError(
            f"{track_rel}: {label} backup length {len(data)} != expected {expected_len}"
        )
    return data


def _expect_str(entry: dict[str, object], key: str, context: str) -> str:
    """Return required string *key* from *entry*, raising `ValueError` otherwise."""
    raw = entry.get(key)
    if not isinstance(raw, str) or not raw:
        raise ValueError(f"{context}: invalid {key} in manifest")
    return raw


def _expect_length(raw: object, label: str, track_rel: str) -> int:
    """Return *raw* as a non-negative int length, raising `ValueError` if invalid."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError(f"{track_rel}: invalid {label} in manifest")
    return raw


def restore_one_track(
    album: Path, run_dir: Path, entry: dict[str, object]
) -> tuple[Path, bool]:
    """Restore raw head/tail bytes of one track; return `(path, was_changed)`."""
    rel = _expect_str(entry, "path", "genre track")
    target = ak_files.inside_run_folder(album, rel)
    current = ts_tag_slice.slice_mp3(target)
    before_sha = _expect_str(entry, "file_sha256_before", rel)
    if current.file_sha256 == before_sha:
        return target, False
    audio_sha = _expect_str(entry, "audio_sha256", rel)
    if current.audio_sha256 != audio_sha:
        raise ValueError(f"{rel}: audio payload changed since backup")
    after_sha = entry.get("file_sha256_after")
    if after_sha is not None and not isinstance(after_sha, str):
        raise ValueError(f"{rel}: invalid file_sha256_after in manifest")
    if isinstance(after_sha, str) and current.file_sha256 != after_sha:
        raise ValueError(f"{rel}: changed since the run; left alone")

    head_len = _expect_length(entry.get("head_len", 0), "head_len", rel)
    tail_len = _expect_length(entry.get("tail_len", 0), "tail_len", rel)
    head = _read_backup_bytes(run_dir, entry.get("head_backup"), head_len, "head", rel)
    tail = _read_backup_bytes(run_dir, entry.get("tail_backup"), tail_len, "tail", rel)

    temp_path = _temp_beside(target)
    try:
        restored_sha = ts_tag_slice.splice_mp3(target, current, head, tail, temp_path)
        if restored_sha != before_sha:
            raise ValueError(f"{rel}: restored bytes did not match pre-write SHA-256")
        os.replace(temp_path, target)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    ak_files.sync_folder(target.parent)
    return target, True
