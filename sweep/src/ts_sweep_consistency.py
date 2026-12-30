"""Library-wide tally of the Entry 1B consistency findings for `sweep --mode scan`.

`ConsistencyTally` folds each scanned album's `ts_inspect.AlbumPlan` into one bucket
per (check, action) pair, counting findings and the albums they came from and keeping a
few escaped example messages. The findings counted per album are every per-track text
finding, every album-check finding (folder notices included), and every `tag_versions`
finding. Formatting helpers build the scan report's text rows and `--json` objects. Pure:
no I/O.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Final

import ts_sweep_located  # noqa: F401 - puts album and shared libraries on sys.path
import stdio_utf8
from ts_consistency_rules import CheckAction, ConsistencyCheck
from ts_inspect import AlbumPlan

#: Maximum distinct example messages kept per (check, action) bucket.
MAX_EXAMPLES: Final = 3
#: Maximum characters kept per example message before an ellipsis marker.
MAX_EXAMPLE_LEN: Final = 60


@dataclass(frozen=True)
class ConsistencyAggregate:
    """One consistency check's findings under one action, across a library scan."""

    check: str
    action: str
    finding_count: int
    album_count: int
    examples: tuple[str, ...]


@dataclass
class _Bucket:
    """Mutable accumulator for one (check, action) pair."""

    finding_count: int = 0
    albums: set[str] = field(default_factory=set)
    examples: list[str] = field(default_factory=list)

    def record(self, album_name: str, message: str) -> None:
        """Count one finding in *album_name*, keeping *message* as an example."""
        self.finding_count += 1
        self.albums.add(album_name)
        safe = stdio_utf8.spell_unsafe(message)
        if len(safe) > MAX_EXAMPLE_LEN:
            safe = f"{safe[:MAX_EXAMPLE_LEN]}..."
        if safe not in self.examples and len(self.examples) < MAX_EXAMPLES:
            self.examples.append(safe)


def _album_findings(plan: AlbumPlan) -> Iterator[tuple[str, str, str]]:
    """Yield (check, action, message) for every consistency finding in *plan*."""
    for finding in plan.consistency.findings:
        yield finding.check.value, finding.action.value, finding.message
    for track in plan.consistency.tracks:
        for text in track.text_findings:
            yield text.check.value, text.action.value, text.message
        fixing = CheckAction.FIX if track.write_tag_version else CheckAction.REPORT
        for message in track.tag_version.findings:
            yield ConsistencyCheck.TAG_VERSIONS.value, fixing.value, message


@dataclass
class ConsistencyTally:
    """Library-wide consistency counts, filled one album at a time."""

    _buckets: dict[tuple[str, str], _Bucket] = field(default_factory=dict)

    def add_album(self, album_name: str, plan: AlbumPlan) -> None:
        """Fold every consistency finding of *plan* (album *album_name*) in."""
        for check, action, message in _album_findings(plan):
            bucket = self._buckets.setdefault((check, action), _Bucket())
            bucket.record(album_name, message)

    def aggregates(self) -> tuple[ConsistencyAggregate, ...]:
        """Return the buckets, most findings first, then by check and action."""
        ordered = sorted(
            self._buckets.items(),
            key=lambda item: (-item[1].finding_count, item[0]),
        )
        return tuple(
            ConsistencyAggregate(
                check=check,
                action=action,
                finding_count=bucket.finding_count,
                album_count=len(bucket.albums),
                examples=tuple(bucket.examples),
            )
            for (check, action), bucket in ordered
        )


def text_rows(aggregates: tuple[ConsistencyAggregate, ...]) -> list[list[str]]:
    """Return one table row per aggregate: check, findings, albums, action, examples."""
    return [
        [
            item.check,
            str(item.finding_count),
            str(item.album_count),
            item.action,
            ", ".join(item.examples),
        ]
        for item in aggregates
    ]


def json_items(
    aggregates: tuple[ConsistencyAggregate, ...],
) -> list[dict[str, object]]:
    """Return *aggregates* as `--json` objects."""
    return [
        {
            "check": item.check,
            "action": item.action,
            "finding_count": item.finding_count,
            "album_count": item.album_count,
            "examples": list(item.examples),
        }
        for item in aggregates
    ]
