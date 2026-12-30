"""Genre vocabulary scan, explicit `rules.toml` rewrite, and lossless byte-for-byte undo.

Scans `TCON` frames across albums to tally genre counts, detect near-duplicate pairs
(normalized token/punctuation match or Levenshtein distance <= 2), flag non-canonical
genres, and count tracks eligible for explicit `[genres.map]` rewrites. Apply saves raw
head/tail MP3 tag-section snapshots under ``<album>/.tagsmith-health/genres/<run-id>/``
under the album lock so undo restores the exact original file bytes.
"""

from __future__ import annotations

import json
import re
import shutil
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import combinations
from pathlib import Path
from typing import Final, Literal

from mutagen import MutagenError
from mutagen.id3 import ID3, ID3NoHeaderError

import th_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ak_album  # noqa: E402 - import follows th_located bootstrap
import ak_files  # noqa: E402 - import follows th_located bootstrap
import ak_run_folders  # noqa: E402 - import follows th_located bootstrap
import th_genres_io  # noqa: E402 - import follows th_located bootstrap
import ts_peer_runs  # noqa: E402 - import follows th_located bootstrap
import ts_undo_state  # noqa: E402 - import follows th_located bootstrap
from th_genres_io import (  # noqa: E402 - re-export layout constants
    GENRES_SUBDIR_NAME as GENRES_SUBDIR_NAME,
    HEALTH_DIR_NAME as HEALTH_DIR_NAME,
    MANIFEST_NAME as MANIFEST_NAME,
)
from ts_errors import PeerRunNewerError  # noqa: E402 - import follows th_located bootstrap
from ts_health_rules import GenreRules  # noqa: E402 - import follows th_located bootstrap
from ts_layout import (  # noqa: E402 - import follows th_located bootstrap
    ART_PEER_LAYOUT,
    IDENTIFY_PEER_LAYOUT,
    TAGSMITH_LAYOUT,
)

#: Action status for genre apply or undo on one album.
GenreActionStatus = Literal["changed", "would_change", "unchanged", "undone", "error"]

#: Minimum length of both genre names before Levenshtein <= 2 flags a near-duplicate.
_MIN_EDIT_DIST_LEN: Final[int] = 4
#: Maximum Levenshtein distance that flags a near-duplicate genre pair.
_MAX_EDIT_DIST: Final[int] = 2
#: Non-alphanumeric delimiter pattern for tokenizing genre names.
_SPLIT_RE: Final[re.Pattern[str]] = re.compile(r"[^0-9a-zA-Z]+")


@dataclass(frozen=True)
class GenreCount:
    """Frequency and policy status for one distinct `TCON` value."""

    genre: str
    track_count: int
    album_count: int
    in_canonical: bool
    mapped_to: str | None


@dataclass(frozen=True)
class GenreNearDuplicate:
    """Two distinct observed genres that look like spelling or punctuation variants."""

    genre_a: str
    genre_b: str
    reason: str


@dataclass(frozen=True)
class GenreScanReport:
    """Complete read-only genre vocabulary scan across one or more albums."""

    counts: tuple[GenreCount, ...]
    near_duplicates: tuple[GenreNearDuplicate, ...]
    non_canonical: tuple[str, ...]
    mappable_tracks: int
    errors: tuple[tuple[Path, str], ...]


@dataclass(frozen=True)
class AlbumGenreAction:
    """Outcome of applying or undoing `[genres.map]` rewrites on one album."""

    album: Path
    status: GenreActionStatus
    changed_tracks: tuple[Path, ...] = ()
    unchanged_count: int = 0
    errors: tuple[tuple[str, str], ...] = ()


def _levenshtein(left: str, right: str) -> int:
    """Return Levenshtein edit distance between *left* and *right*."""
    if len(left) < len(right):
        left, right = right, left
    prev = list(range(len(right) + 1))
    for i, ch_l in enumerate(left, start=1):
        curr = [i]
        for j, ch_r in enumerate(right, start=1):
            cost = 0 if ch_l == ch_r else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _near_duplicate_reason(left: str, right: str) -> str | None:
    """Return a short reason if *left* and *right* are near-duplicates, else `None`."""
    folded_l = left.casefold()
    folded_r = right.casefold()
    if folded_l == folded_r:
        return "case"
    raw_tokens_l = [tok for tok in _SPLIT_RE.split(folded_l) if tok]
    raw_tokens_r = [tok for tok in _SPLIT_RE.split(folded_r) if tok]
    if raw_tokens_l and sorted(raw_tokens_l) == sorted(raw_tokens_r):
        return "tokens/punctuation"
    collapsed_l = "".join(raw_tokens_l)
    collapsed_r = "".join(raw_tokens_r)
    if collapsed_l and collapsed_l == collapsed_r:
        return "spacing/punctuation"
    if (
        min(len(folded_l), len(folded_r)) >= _MIN_EDIT_DIST_LEN
        and _levenshtein(folded_l, folded_r) <= _MAX_EDIT_DIST
    ):
        return "edit distance"
    return None


def _read_tcon_values(track: Path) -> list[str] | str:
    """Return stripped non-empty `TCON` strings from *track*, or an error string."""
    try:
        try:
            tags = ID3(track, translate=False, load_v1=False)
        except ID3NoHeaderError:
            tags = ID3(track, translate=False, load_v1=True)
    except ID3NoHeaderError:
        return []
    except (MutagenError, OSError) as exc:
        return str(exc)
    frame = tags.get("TCON")
    if frame is None or not frame.text:
        return []
    return [str(item).strip() for item in frame.text if str(item).strip()]


def scan_genres(
    album_tracks: Sequence[tuple[Path, Sequence[Path]]],
    rules: GenreRules,
) -> GenreScanReport:
    """Scan `TCON` values across *album_tracks* against *rules* without modifying files."""
    track_counts: dict[str, int] = defaultdict(int)
    album_sets: dict[str, set[Path]] = defaultdict(set)
    errors: list[tuple[Path, str]] = []
    mappable_tracks = 0

    for album, tracks in album_tracks:
        for track in tracks:
            values = _read_tcon_values(track)
            if isinstance(values, str):
                errors.append((track, values))
                continue
            track_mappable = False
            for genre in values:
                track_counts[genre] += 1
                album_sets[genre].add(album)
                if genre in rules.mapping:
                    track_mappable = True
            if track_mappable:
                mappable_tracks += 1

    canonical_set = set(rules.canonical)
    sorted_genres = sorted(
        track_counts,
        key=lambda name: (-track_counts[name], name.casefold(), name),
    )
    counts = tuple(
        GenreCount(
            genre=genre,
            track_count=track_counts[genre],
            album_count=len(album_sets[genre]),
            in_canonical=(not canonical_set or genre in canonical_set),
            mapped_to=rules.mapping.get(genre),
        )
        for genre in sorted_genres
    )
    non_canonical = (
        tuple(item.genre for item in counts if not item.in_canonical)
        if canonical_set
        else ()
    )
    near_dups: list[GenreNearDuplicate] = []
    for genre_a, genre_b in combinations(sorted(track_counts), 2):
        reason = _near_duplicate_reason(genre_a, genre_b)
        if reason is not None:
            near_dups.append(GenreNearDuplicate(genre_a, genre_b, reason))

    return GenreScanReport(
        counts=counts,
        near_duplicates=tuple(near_dups),
        non_canonical=non_canonical,
        mappable_tracks=mappable_tracks,
        errors=tuple(errors),
    )


def _find_dirty_tracks(
    album: Path, tracks: Sequence[Path], mapping: Mapping[str, str]
) -> tuple[list[Path], list[tuple[str, str]], int]:
    """Return `(dirty_tracks, read_errors, unchanged_count)` for *tracks*."""
    dirty: list[Path] = []
    errors: list[tuple[str, str]] = []
    for track in tracks:
        values = _read_tcon_values(track)
        if isinstance(values, str):
            errors.append((track.relative_to(album).as_posix(), values))
            continue
        if any(val in mapping for val in values):
            dirty.append(track)
    unchanged = len(tracks) - len(dirty) - len(errors)
    return dirty, errors, unchanged


def _backup_track_tags(
    run_dir: Path, album: Path, track: Path, taken: set[str]
) -> dict[str, object]:
    """Snapshot raw head/tail bytes of *track* into *run_dir* and return its record."""
    return th_genres_io.backup_track_tags(run_dir, album, track, taken)


def _rewrite_tcon(
    track: Path,
    mapping: dict[str, str],
    *,
    expected_audio_sha: str | None = None,
    before_replace: Callable[[str], None] | None = None,
) -> str | None:
    """Atomically rewrite mapped `TCON` entries on *track* via `th_genres_io`."""
    return th_genres_io.rewrite_tcon_atomic(
        track,
        mapping,
        expected_audio_sha=expected_audio_sha,
        before_replace=before_replace,
    )


def _restore_one_track(
    album: Path, run_dir: Path, entry: dict[str, object]
) -> tuple[Path, bool]:
    """Restore raw head/tail bytes of one track; return `(path, was_changed)`."""
    return th_genres_io.restore_one_track(album, run_dir, entry)


def apply_album_genres(
    album: Path,
    tracks: Sequence[Path],
    rules: GenreRules,
    *,
    dry_run: bool = False,
    acquire_lock: ak_album.AcquireLock = ak_album.acquire_album_lock,
) -> AlbumGenreAction:
    """Apply explicit `rules.mapping` rewrites to `TCON` on *album* with raw tag backup."""
    if not rules.mapping or not tracks:
        return AlbumGenreAction(
            album=album, status="unchanged", unchanged_count=len(tracks)
        )

    if dry_run:
        dirty, errors, unchanged = _find_dirty_tracks(album, tracks, rules.mapping)
        if not dirty:
            status: GenreActionStatus = "error" if errors else "unchanged"
            return AlbumGenreAction(
                album=album,
                status=status,
                unchanged_count=unchanged,
                errors=tuple(errors),
            )
        return AlbumGenreAction(
            album=album,
            status="would_change",
            changed_tracks=tuple(dirty),
            unchanged_count=unchanged,
            errors=tuple(errors),
        )

    mapping_dict = dict(rules.mapping)
    changed: list[Path] = []
    with ak_album.album_lock(album, TAGSMITH_LAYOUT, acquire=acquire_lock):
        dirty, errors, unchanged = _find_dirty_tracks(album, tracks, rules.mapping)
        if not dirty:
            no_dirty_status: GenreActionStatus = "error" if errors else "unchanged"
            return AlbumGenreAction(
                album=album,
                status=no_dirty_status,
                unchanged_count=unchanged,
                errors=tuple(errors),
            )

        pending_halves = tuple(
            half for half in ts_undo_state.pending_halves(album) if half != "genres"
        )
        if pending_halves:
            names = ", ".join(pending_halves)
            msg = f"pending {names} run(s) exist; accept or undo them before rewriting genres"
            return AlbumGenreAction(
                album=album,
                status="error",
                unchanged_count=unchanged,
                errors=(("", msg),),
            )

        genres_root = th_genres_io.genres_root(album)
        genres_root.mkdir(parents=True, exist_ok=True)
        run_id_prefix = datetime.now(UTC).strftime(ak_run_folders.RUN_ID_FORMAT)
        run_dir = ak_run_folders.make_exclusive_dir(genres_root, run_id_prefix)

        taken: set[str] = set()
        records: list[dict[str, object]] = []
        for track in dirty:
            rel = track.relative_to(album).as_posix()
            rec: dict[str, object] | None = None
            try:
                rec = _backup_track_tags(run_dir, album, track, taken)

                def _record_before_replace(
                    after_sha: str, entry: dict[str, object] = rec
                ) -> None:
                    entry["file_sha256_after"] = after_sha
                    th_genres_io.write_manifest(run_dir, "applied", [*records, entry])
                    records.append(entry)

                after_sha = _rewrite_tcon(
                    track,
                    mapping_dict,
                    expected_audio_sha=str(rec["audio_sha256"]),
                    before_replace=_record_before_replace,
                )
            except Exception as exc:
                if rec is not None and rec not in records:
                    for key in ("head_backup", "tail_backup"):
                        bpath = rec.get(key)
                        if isinstance(bpath, str):
                            (run_dir / bpath).unlink(missing_ok=True)
                errors.append((rel, f"{type(exc).__name__}: {exc}"))
            else:
                if after_sha is not None:
                    changed.append(track)
                else:
                    for key in ("head_backup", "tail_backup"):
                        bpath = rec.get(key)
                        if isinstance(bpath, str):
                            (run_dir / bpath).unlink(missing_ok=True)
                    unchanged += 1

        if not records:
            shutil.rmtree(run_dir, ignore_errors=True)

    if errors and not changed:
        final_status: GenreActionStatus = "error"
    elif changed:
        final_status = "changed"
    else:
        final_status = "unchanged"
    return AlbumGenreAction(
        album=album,
        status=final_status,
        changed_tracks=tuple(changed),
        unchanged_count=unchanged,
        errors=tuple(errors),
    )


def undo_album_genres(
    album: Path,
    *,
    acquire_lock: ak_album.AcquireLock = ak_album.acquire_album_lock,
) -> AlbumGenreAction:
    """Restore the newest applied genre rewrite run on *album*, byte for byte."""
    genres_root = th_genres_io.genres_root(album)
    if not genres_root.is_dir():
        return AlbumGenreAction(album=album, status="unchanged")

    with ak_album.album_lock(album, TAGSMITH_LAYOUT, acquire=acquire_lock):
        try:
            found = th_genres_io.newest_pending_run(genres_root)
        except ValueError as exc:
            return AlbumGenreAction(
                album=album, status="error", errors=(("", str(exc)),)
            )
        if found is None:
            return AlbumGenreAction(album=album, status="unchanged")
        run_dir, manifest = found
        try:
            ts_peer_runs.refuse_if_peer_newer(
                album,
                run_dir.name,
                TAGSMITH_LAYOUT,
                ART_PEER_LAYOUT,
                IDENTIFY_PEER_LAYOUT,
            )
        except PeerRunNewerError as exc:
            return AlbumGenreAction(
                album=album, status="error", errors=(("", str(exc)),)
            )
        raw_tracks = manifest.get("tracks")
        entries = raw_tracks if isinstance(raw_tracks, list) else []

        restored: list[Path] = []
        unchanged = 0
        errors: list[tuple[str, str]] = []
        marked_any = False
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            if entry.get("undone") is True:
                unchanged += 1
                continue
            rel = str(entry.get("path", "<unknown>"))
            try:
                path, changed = _restore_one_track(album, run_dir, entry)
            except Exception as exc:
                errors.append((rel, f"{type(exc).__name__}: {exc}"))
            else:
                entry["undone"] = True
                marked_any = True
                if changed:
                    restored.append(path)
                else:
                    unchanged += 1

        if not errors or marked_any:
            updated = dict(manifest)
            if not errors:
                updated["state"] = "undone"
            ak_files.write_confirmed(
                run_dir / MANIFEST_NAME,
                (json.dumps(updated, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            )

    if errors and not restored:
        status: GenreActionStatus = "error"
    elif restored:
        status = "undone"
    else:
        status = "unchanged"
    return AlbumGenreAction(
        album=album,
        status=status,
        changed_tracks=tuple(restored),
        unchanged_count=unchanged,
        errors=tuple(errors),
    )
