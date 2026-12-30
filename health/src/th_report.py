"""Text, JSON, and counts-line formatters for `tagsmith health`.

Formats scan, apply, and undo reports and guarantees the exact single final counts line
required by the Tagsmith Dock app and Shared Interface Contract #2:

- ``scan``: ``albums <N> · corrupt <N> · fake320 <N> · gain <N> · duplicates <N> · genres <N> · unmapped <N> · errors <N>``
- ``apply``: ``changed <N> · unchanged <N> · errors <N>``
- ``undo``: ``undone <N> · unchanged <N> · errors <N>``

Each appends `` · undo tags <0|1> · undo art <0|1> · undo identify <0|1>`` when
*undo_suffix* is provided (single-album ``--progress-lines`` runs).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import th_located  # noqa: F401 - puts shared libraries on sys.path
import ak_summary  # noqa: E402 - import follows th_located bootstrap
from th_duplicates import DuplicateReport
from th_gain import AlbumGainAction, AlbumGainScan
from th_genres import AlbumGenreAction, GenreScanReport
from th_integrity import TrackIntegrity

#: Suffix pairs appended to counts lines on `--album --progress-lines`.
UndoSuffix = Sequence[tuple[str, int]]


@dataclass(frozen=True)
class ScanSummary:
    """Aggregated read-only health scan results across one or more albums."""

    target: Path
    checks: tuple[str, ...]
    album_count: int
    integrity: tuple[TrackIntegrity, ...] = ()
    gain: tuple[AlbumGainScan, ...] = ()
    duplicates: DuplicateReport | None = None
    genres: GenreScanReport | None = None
    errors: tuple[str, ...] = ()

    @property
    def corrupt_count(self) -> int:
        """Number of corrupt/truncated tracks."""
        return sum(item.status == "corrupt" for item in self.integrity)

    @property
    def fake320_count(self) -> int:
        """Number of suspected fake-320 tracks."""
        return sum(item.status == "suspected_fake_320" for item in self.integrity)

    @property
    def gain_issue_count(self) -> int:
        """Number of albums needing MP3Gain (unprocessed or wrong target)."""
        return sum(item.status in ("unprocessed", "wrong_target") for item in self.gain)

    @property
    def duplicate_count(self) -> int:
        """Number of duplicate track groups."""
        return len(self.duplicates.groups) if self.duplicates is not None else 0

    @property
    def genre_count(self) -> int:
        """Number of distinct `TCON` values observed."""
        return len(self.genres.counts) if self.genres is not None else 0

    @property
    def unmapped_count(self) -> int:
        """Number of non-canonical genres observed."""
        return len(self.genres.non_canonical) if self.genres is not None else 0

    @property
    def error_count(self) -> int:
        """Number of scan errors across integrity, gain, duplicates, genres, and top-level."""
        dup_errs = (
            len(self.duplicates.skipped_unreadable)
            if self.duplicates is not None
            else 0
        )
        genre_errs = len(self.genres.errors) if self.genres is not None else 0
        return (
            len(self.errors)
            + sum(item.status == "error" for item in self.integrity)
            + sum(item.status == "error" for item in self.gain)
            + dup_errs
            + genre_errs
        )

    @property
    def has_errors(self) -> bool:
        """True when any unreadable file or scan error was encountered."""
        return self.error_count > 0


@dataclass(frozen=True)
class ActionSummary:
    """Aggregated apply or undo results across one or more albums."""

    mode: str
    target: Path
    checks: tuple[str, ...]
    dry_run: bool
    changed_count: int
    unchanged_count: int
    error_count: int
    changed_paths: tuple[Path, ...] = ()
    gain_actions: tuple[AlbumGainAction, ...] = ()
    genre_actions: tuple[AlbumGenreAction, ...] = ()
    errors: tuple[str, ...] = ()
    changed_list_error: str | None = None


def _format_suffix(undo_suffix: UndoSuffix | None) -> str:
    """Format optional `(label, count)` pairs as ``' · label N'``."""
    if not undo_suffix:
        return ""
    return "".join(f" · {label} {value}" for label, value in undo_suffix)


def scan_counts_line(
    summary: ScanSummary, *, undo_suffix: UndoSuffix | None = None
) -> str:
    """Return the exact single final counts line for ``--mode scan``."""
    base = (
        f"albums {summary.album_count}"
        f" · corrupt {summary.corrupt_count}"
        f" · fake320 {summary.fake320_count}"
        f" · gain {summary.gain_issue_count}"
        f" · duplicates {summary.duplicate_count}"
        f" · genres {summary.genre_count}"
        f" · unmapped {summary.unmapped_count}"
        f" · errors {summary.error_count}"
    )
    return base + _format_suffix(undo_suffix)


def action_counts_line(
    summary: ActionSummary, *, undo_suffix: UndoSuffix | None = None
) -> str:
    """Return the exact single final counts line for ``--mode apply`` or ``undo``."""
    lead = "undone" if summary.mode == "undo" else "changed"
    base = (
        f"{lead} {summary.changed_count}"
        f" · unchanged {summary.unchanged_count}"
        f" · errors {summary.error_count}"
    )
    return base + _format_suffix(undo_suffix)


def format_scan_text(
    summary: ScanSummary, *, undo_suffix: UndoSuffix | None = None
) -> str:
    """Render a human-readable health scan report ending with `scan_counts_line`."""
    lines: list[str] = []
    for item in summary.integrity:
        if item.status != "ok":
            detail = f" ({item.detail})" if item.detail else ""
            lines.append(f"integrity [{item.status}] {item.path}{detail}")
    for gain_item in summary.gain:
        if gain_item.status in ("unprocessed", "wrong_target", "error"):
            detail = f" ({gain_item.detail})" if gain_item.detail else ""
            lines.append(f"gain [{gain_item.status}] {gain_item.album}{detail}")
    if summary.duplicates is not None:
        for group in summary.duplicates.groups:
            paths = ", ".join(str(t.path) for t in group.tracks)
            lines.append(
                f"duplicate [{group.match_kind} {group.similarity:.2f}] "
                f"{group.norm_artist} - {group.norm_title}: {paths}"
            )
        for pair in summary.duplicates.album_pairs:
            lines.append(
                f"duplicate-album [{pair.matched_tracks}/{pair.smaller_album_tracks}] "
                f"{pair.album_a} <-> {pair.album_b}"
            )
        for skipped_path in summary.duplicates.skipped_unreadable:
            lines.append(f"duplicate [error] {skipped_path}: unreadable")
    if summary.genres is not None:
        for gc in summary.genres.counts:
            flags: list[str] = []
            if not gc.in_canonical:
                flags.append("non-canonical")
            if gc.mapped_to is not None:
                flags.append(f"-> {gc.mapped_to}")
            tag = f" [{' '.join(flags)}]" if flags else ""
            lines.append(
                f"genre {gc.genre!r}: {gc.track_count} tracks, {gc.album_count} albums{tag}"
            )
        for dup in summary.genres.near_duplicates:
            lines.append(
                f"genre-near-duplicate [{dup.reason}]: {dup.genre_a!r} <-> {dup.genre_b!r}"
            )
        for track_path, msg in summary.genres.errors:
            lines.append(f"genres [error] {track_path}: {msg}")
    for err in summary.errors:
        lines.append(f"error: {err}")
    lines.append(scan_counts_line(summary, undo_suffix=undo_suffix))
    return ak_summary.report_text(lines)


def format_scan_json(summary: ScanSummary) -> str:
    """Render *summary* as structured JSON."""
    payload: dict[str, object] = {
        "mode": "scan",
        "target": str(summary.target),
        "checks": list(summary.checks),
        "counts": {
            "albums": summary.album_count,
            "corrupt": summary.corrupt_count,
            "fake320": summary.fake320_count,
            "gain": summary.gain_issue_count,
            "duplicates": summary.duplicate_count,
            "genres": summary.genre_count,
            "unmapped": summary.unmapped_count,
            "errors": summary.error_count,
        },
        "integrity": [
            {
                "path": str(item.path),
                "status": item.status,
                "bitrate_kbps": item.bitrate_kbps,
                "detail": item.detail,
            }
            for item in summary.integrity
            if item.status != "ok"
        ],
        "gain": [
            {
                "album": str(item.album),
                "status": item.status,
                "track_count": item.track_count,
                "implied_db": item.implied_db,
                "album_peak": item.album_peak,
                "detail": item.detail,
            }
            for item in summary.gain
        ],
        "duplicates": (
            {
                "groups": [
                    {
                        "artist": grp.norm_artist,
                        "title": grp.norm_title,
                        "match_kind": grp.match_kind,
                        "similarity": grp.similarity,
                        "method": grp.method,
                        "tracks": [str(t.path) for t in grp.tracks],
                    }
                    for grp in summary.duplicates.groups
                ],
                "album_pairs": [
                    {
                        "album_a": str(p.album_a),
                        "album_b": str(p.album_b),
                        "matched_tracks": p.matched_tracks,
                        "smaller_album_tracks": p.smaller_album_tracks,
                        "overlap_ratio": p.overlap_ratio,
                    }
                    for p in summary.duplicates.album_pairs
                ],
                "skipped_unreadable": [
                    str(path) for path in summary.duplicates.skipped_unreadable
                ],
            }
            if summary.duplicates is not None
            else None
        ),
        "genres": (
            {
                "counts": [
                    {
                        "genre": gc.genre,
                        "track_count": gc.track_count,
                        "album_count": gc.album_count,
                        "in_canonical": gc.in_canonical,
                        "mapped_to": gc.mapped_to,
                    }
                    for gc in summary.genres.counts
                ],
                "near_duplicates": [
                    {
                        "genre_a": nd.genre_a,
                        "genre_b": nd.genre_b,
                        "reason": nd.reason,
                    }
                    for nd in summary.genres.near_duplicates
                ],
                "non_canonical": list(summary.genres.non_canonical),
                "mappable_tracks": summary.genres.mappable_tracks,
                "errors": [
                    {"path": str(path), "error": msg}
                    for path, msg in summary.genres.errors
                ],
            }
            if summary.genres is not None
            else None
        ),
        "errors": list(summary.errors),
    }
    return json.dumps(payload, indent=2, allow_nan=False) + "\n"


def format_action_text(
    summary: ActionSummary, *, undo_suffix: UndoSuffix | None = None
) -> str:
    """Render a human-readable apply/undo report ending with `action_counts_line`."""
    lines: list[str] = []
    for gain_act in summary.gain_actions:
        if gain_act.status != "unchanged":
            detail = f" ({gain_act.detail})" if gain_act.detail else ""
            lines.append(f"gain [{gain_act.status}] {gain_act.album}{detail}")
    for genre_act in summary.genre_actions:
        if genre_act.status != "unchanged":
            lines.append(
                f"genres [{genre_act.status}] {genre_act.album} "
                f"({len(genre_act.changed_tracks)} tracks)"
            )
        for rel, msg in genre_act.errors:
            err_target = genre_act.album if rel in ("", ".") else genre_act.album / rel
            lines.append(f"genres [error] {err_target}: {msg}")
    for err in summary.errors:
        lines.append(f"error: {err}")
    lines.append(action_counts_line(summary, undo_suffix=undo_suffix))
    return ak_summary.report_text(lines)


def format_action_json(summary: ActionSummary) -> str:
    """Render an apply/undo *summary* as structured JSON."""
    lead = "undone" if summary.mode == "undo" else "changed"
    all_errors = list(summary.errors)
    for gain_act in summary.gain_actions:
        if gain_act.status == "error":
            detail = f": {gain_act.detail}" if gain_act.detail else ""
            all_errors.append(f"gain {gain_act.album}{detail}")
    for genre_act in summary.genre_actions:
        for rel, msg in genre_act.errors:
            err_target = genre_act.album if rel in ("", ".") else genre_act.album / rel
            all_errors.append(f"genres {err_target}: {msg}")
    payload: dict[str, object] = {
        "mode": summary.mode,
        "target": str(summary.target),
        "checks": list(summary.checks),
        "dry_run": summary.dry_run,
        "counts": {
            lead: summary.changed_count,
            "unchanged": summary.unchanged_count,
            "errors": summary.error_count,
        },
        "changed_paths": [str(path) for path in summary.changed_paths],
        "errors": all_errors,
    }
    return json.dumps(payload, indent=2, allow_nan=False) + "\n"
