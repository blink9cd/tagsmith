"""Fast, read-only, in-process library scan aggregator and clean-album pre-scanner.

Walks a music library via `library_walk.album_dirs` (which skips symlinked artist and
album folders), reports albums reached through a link via `ts_sweep_links`, inspects every MP3 via
`ts_inspect.inspect_track` without creating locks or `.tagsmith/` folders, then plans
each fully readable album's consistency pass (`ts_inspect.embed_consistency`),
and aggregates non-standard fields, untypable characters, and consistency findings
(`ts_sweep_consistency`) across all scanned albums. An album with an unreadable track
gets no consistency pass: the album checks would misjudge it without that track. Pure
formatters build text tables (`ak_summary`) and structured JSON reports.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import ts_sweep_located  # noqa: F401 - puts album and shared libraries on sys.path
import ak_album
import ak_summary
import library_walk
import stdio_utf8
import ts_inspect
import ts_sweep_consistency
import ts_sweep_links
from ak_errors import AlbumKitError
from ts_char_types import CharKind
from ts_chars import HitKind
from ts_fields import FieldAction
from ts_layout import TAGSMITH_LAYOUT
from ts_rules import Rules
from ts_sweep_consistency import ConsistencyAggregate, ConsistencyTally

#: Maximum distinct sample values retained per field or character kind.
MAX_SAMPLES: Final = 3
#: Maximum characters retained per sample value before appending an ellipsis marker.
MAX_SAMPLE_LEN: Final = 60
#: Indentation for structured `--json` scan output.
_JSON_INDENT: Final = 2
#: Fallback action label for unmappable characters.
_UNMAPPABLE_ACTION: Final = "report"


@dataclass(frozen=True)
class FieldAggregate:
    """Aggregated non-standard field or duplicate notice across a library scan."""

    key: str
    action: str
    duplicate: bool
    track_count: int
    album_count: int
    samples: tuple[str, ...]


@dataclass(frozen=True)
class CharAggregate:
    """Aggregated untypable or unmappable character findings across a library scan."""

    kind: str
    action: str
    occurrences: int
    track_count: int
    examples: tuple[str, ...]


@dataclass(frozen=True)
class LibraryScanReport:
    """Complete read-only scan summary across a library."""

    library: Path
    rules_digest: str
    albums_scanned: int
    albums_dirty: int
    albums_skipped: int
    tracks_scanned: int
    tracks_dirty: int
    errors: tuple[str, ...]
    fields: tuple[FieldAggregate, ...]
    characters: tuple[CharAggregate, ...]
    consistency: tuple[ConsistencyAggregate, ...] = ()


@dataclass
class _FieldBucket:
    """Mutable accumulator for one canonical field key during a library scan."""

    key: str
    action: str
    duplicate: bool
    track_count: int = 0
    albums: set[str] = field(default_factory=set)
    samples: list[str] = field(default_factory=list)

    def record(self, album_name: str, sample: str) -> None:
        """Record one track finding for *album_name* with optional *sample* value."""
        self.track_count += 1
        self.albums.add(album_name)
        cleaned = _truncate_sample(sample)
        if cleaned and cleaned not in self.samples and len(self.samples) < MAX_SAMPLES:
            self.samples.append(cleaned)


@dataclass
class _CharBucket:
    """Mutable accumulator for one character hit kind during a library scan."""

    kind: str
    action: str
    occurrences: int = 0
    track_count: int = 0
    examples: list[str] = field(default_factory=list)

    def add_example(self, before: str, after: str | None) -> None:
        """Add one distinct escaped example up to `MAX_SAMPLES`."""
        if len(self.examples) >= MAX_SAMPLES:
            return
        safe_before = _truncate_sample(before)
        if after is None:
            example = safe_before
        else:
            safe_after = _truncate_sample(after)
            example = f"{safe_before} -> {safe_after}"
        if example not in self.examples:
            self.examples.append(example)


def _truncate_sample(value: str) -> str:
    """Escape unsafe control characters and cap *value* to `MAX_SAMPLE_LEN`."""
    safe = stdio_utf8.spell_unsafe(value)
    if len(safe) > MAX_SAMPLE_LEN:
        return f"{safe[:MAX_SAMPLE_LEN]}..."
    return safe


def _char_action_label(kind: HitKind, rules: Rules) -> str:
    """Return the policy action name for *kind* under *rules*."""
    if isinstance(kind, CharKind):
        return rules.characters.actions[kind].value
    return _UNMAPPABLE_ACTION


def _kind_name(kind: HitKind) -> str:
    """Return the string label for a character hit kind."""
    return kind.value if isinstance(kind, CharKind) else kind


def _accumulate_track(
    album_name: str,
    plan: ts_inspect.TrackPlan,
    rules: Rules,
    fields: dict[tuple[str, str], _FieldBucket],
    chars: dict[str, _CharBucket],
) -> None:
    """Fold one `TrackPlan` into the mutable *fields* and *chars* accumulators."""
    for finding in plan.field_findings:
        if finding.action is FieldAction.PROTECTED and not finding.duplicate:
            continue
        bucket_key = (finding.key, finding.action.value)
        bucket = fields.get(bucket_key)
        if bucket is None:
            bucket = _FieldBucket(
                key=finding.key,
                action=finding.action.value,
                duplicate=finding.duplicate,
            )
            fields[bucket_key] = bucket
        bucket.record(album_name, finding.sample)

    seen_kinds: set[str] = set()
    for check in plan.text_checks:
        for hit in check.hits:
            name = _kind_name(hit.kind)
            char_bucket = chars.get(name)
            if char_bucket is None:
                char_bucket = _CharBucket(
                    kind=name,
                    action=_char_action_label(hit.kind, rules),
                )
                chars[name] = char_bucket
            char_bucket.occurrences += hit.count
            char_bucket.add_example(hit.before, hit.after)
            seen_kinds.add(name)
    for name in seen_kinds:
        chars[name].track_count += 1


def _inspect_tracks(
    album: Path,
    album_name: str,
    tracks: tuple[Path, ...],
    rules: Rules,
    errors: list[str],
) -> list[ts_inspect.TrackPlan]:
    """Inspect each of *tracks*, recording an unreadable one in *errors*."""
    plans = []
    for track in tracks:
        try:
            plans.append(ts_inspect.inspect_track(track, rules))
        except (AlbumKitError, OSError) as error:
            rel = track.relative_to(album).as_posix()
            errors.append(f"{album_name}/{rel}: {error}")
    return plans


def _tally_album(
    album: Path,
    album_name: str,
    plans: list[ts_inspect.TrackPlan],
    rules: Rules,
    tally: ConsistencyTally,
    errors: list[str],
) -> list[ts_inspect.TrackPlan]:
    """Plan *album*'s consistency pass over its track *plans* and tally it.

    Returns the plans with their consistency share embedded, so the caller's
    dirtiness covers consistency writes; on an error, records it and returns *plans*.
    """
    try:
        album_plan = ts_inspect.embed_consistency(album, plans, rules)
    except (AlbumKitError, OSError) as error:
        errors.append(f"{album_name}: consistency checks: {error}")
        return plans
    tally.add_album(album_name, album_plan)
    return list(album_plan.plans)


def scan_library(
    library: Path,
    rules: Rules,
    *,
    notice: Callable[[str], None] | None = None,
) -> LibraryScanReport:
    """Walk *library* read-only and aggregate non-standard fields and untypable chars."""
    errors: list[str] = []

    def _on_skip(artist_name: str) -> None:
        message = f"skipped artist {artist_name}: cannot list folder"
        errors.append(message)
        if notice is not None:
            notice(message)

    albums = library_walk.album_dirs(library, on_skip=_on_skip)
    linked = ts_sweep_links.linked_albums(library, _on_skip)
    linked_set = frozenset(linked)
    albums = [
        album
        for album in albums
        if album.relative_to(library).as_posix() not in linked_set
    ]
    fields: dict[tuple[str, str], _FieldBucket] = {}
    chars: dict[str, _CharBucket] = {}
    tally = ConsistencyTally()
    albums_scanned = 0
    albums_dirty = 0
    albums_skipped = len(linked)
    tracks_scanned = 0
    tracks_dirty = 0

    for album_name in linked:
        if notice is not None:
            notice(
                f"skipped album {album_name}: reached through a link or outside "
                "the library; not scanned"
            )

    for album in albums:
        album_name = album.relative_to(library).as_posix()
        try:
            discovery = ak_album.discover_tracks(album, TAGSMITH_LAYOUT)
        except (AlbumKitError, OSError) as error:
            errors.append(f"{album_name}: {error}")
            continue
        albums_scanned += 1
        plans = _inspect_tracks(album, album_name, discovery.tracks, rules, errors)
        if len(plans) == len(discovery.tracks):
            plans = _tally_album(album, album_name, plans, rules, tally, errors)
        for plan in plans:
            _accumulate_track(album_name, plan, rules, fields, chars)
        tracks_scanned += len(plans)
        dirty = sum(plan.needs_change for plan in plans)
        tracks_dirty += dirty
        albums_dirty += dirty > 0

    sorted_fields = tuple(
        FieldAggregate(
            key=b.key,
            action=b.action,
            duplicate=b.duplicate,
            track_count=b.track_count,
            album_count=len(b.albums),
            samples=tuple(b.samples),
        )
        for b in sorted(
            fields.values(), key=lambda item: (-item.track_count, item.key, item.action)
        )
    )
    sorted_chars = tuple(
        CharAggregate(
            kind=b.kind,
            action=b.action,
            occurrences=b.occurrences,
            track_count=b.track_count,
            examples=tuple(b.examples),
        )
        for b in sorted(chars.values(), key=lambda item: (-item.occurrences, item.kind))
    )
    return LibraryScanReport(
        library=library,
        rules_digest=rules.digest,
        albums_scanned=albums_scanned,
        albums_dirty=albums_dirty,
        albums_skipped=albums_skipped,
        tracks_scanned=tracks_scanned,
        tracks_dirty=tracks_dirty,
        errors=tuple(errors),
        fields=sorted_fields,
        characters=sorted_chars,
        consistency=tally.aggregates(),
    )


def album_needs_change(album: Path, rules: Rules) -> bool:
    """Return True if any track in *album* needs a change under *rules* (or on error).

    The change may be a field/text edit or a consistency write (an opt-in rename included),
    judged over the whole album as `album --mode apply` judges it.

    Used by `--mode apply` to pre-scan candidate albums in-process and skip clean
    albums without spawning a child process or creating `.tagsmith/`. Any discovery or
    read error returns True so the child handles and records the failure explicitly.
    """
    try:
        discovery = ak_album.discover_tracks(album, TAGSMITH_LAYOUT)
        return ts_inspect.inspect_album(album, discovery.tracks, rules).needs_change
    except (AlbumKitError, OSError):
        return True


def format_library_scan_text(report: LibraryScanReport, *, prog: str) -> str:
    """Format *report* as human-readable tables for fields, characters, and counts."""
    album_word = "album" if report.albums_scanned == 1 else "albums"
    track_word = "track" if report.tracks_scanned == 1 else "tracks"
    counted = (
        f"{report.albums_scanned} {album_word}, {report.tracks_scanned} {track_word}"
    )
    lines = ak_summary.header_lines(prog, "scan", counted, report.library)

    lines.append("Non-standard fields:")
    if report.fields:
        field_rows = [
            [
                item.key,
                str(item.track_count),
                str(item.album_count),
                item.action,
                ", ".join(item.samples) if item.samples else ak_summary.EMPTY,
            ]
            for item in report.fields
        ]
        lines.extend(
            ak_summary.table(
                ["#", "field", "tracks", "albums", "action", "samples"],
                field_rows,
                [""] * len(field_rows),
            )
        )
    else:
        lines.append("  (none)")

    lines.append("")
    lines.append("Untypable characters:")
    if report.characters:
        char_rows = [
            [
                item.kind,
                str(item.occurrences),
                str(item.track_count),
                item.action,
                ", ".join(item.examples) if item.examples else ak_summary.EMPTY,
            ]
            for item in report.characters
        ]
        lines.extend(
            ak_summary.table(
                ["#", "kind", "occurrences", "tracks", "action", "examples"],
                char_rows,
                [""] * len(char_rows),
            )
        )
    else:
        lines.append("  (none)")

    lines.append("")
    lines.append("Consistency checks:")
    if report.consistency:
        rows = ts_sweep_consistency.text_rows(report.consistency)
        lines.extend(
            ak_summary.table(
                ["#", "check", "findings", "albums", "action", "examples"],
                rows,
                [""] * len(rows),
            )
        )
    else:
        lines.append("  (none)")

    if report.errors:
        lines.append("")
        lines.append("Errors:")
        for err in report.errors:
            lines.append(f"  {err}")

    lines.append("")
    lines.append(
        ak_summary.counts_line(
            ("albums", report.albums_scanned),
            ("dirty albums", report.albums_dirty),
            ("skipped", report.albums_skipped),
            ("tracks", report.tracks_scanned),
            ("dirty tracks", report.tracks_dirty),
            ("errors", len(report.errors)),
        )
    )
    return ak_summary.report_text(lines)


def format_library_scan_json(report: LibraryScanReport) -> str:
    """Format *report* as an indented UTF-8 JSON object."""
    payload = {
        "mode": "scan",
        "library": str(report.library),
        "rules_digest": report.rules_digest,
        "albums_scanned": report.albums_scanned,
        "albums_dirty": report.albums_dirty,
        "albums_skipped": report.albums_skipped,
        "tracks_scanned": report.tracks_scanned,
        "tracks_dirty": report.tracks_dirty,
        "errors": list(report.errors),
        "fields": [
            {
                "key": item.key,
                "action": item.action,
                "duplicate": item.duplicate,
                "track_count": item.track_count,
                "album_count": item.album_count,
                "samples": list(item.samples),
            }
            for item in report.fields
        ],
        "characters": [
            {
                "kind": item.kind,
                "action": item.action,
                "occurrences": item.occurrences,
                "track_count": item.track_count,
                "examples": list(item.examples),
            }
            for item in report.characters
        ],
        "consistency": ts_sweep_consistency.json_items(report.consistency),
    }
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"
