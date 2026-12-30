"""Choose among measured candidates by the configured ranking rules.

Among candidates at the minimum or more: exact matches before other editions, then
nearest to square, then most pixels, then source order. With none at the minimum, the
largest whatever its edition, and the report says so.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
from ta_types import (
    SOURCE_LABELS,
    SOURCE_ORDER,
    Candidate,
    MatchKind,
    Measured,
)

#: Matched candidates downloaded and measured per source.
MAX_MEASURED_PER_SOURCE: Final = 3


@dataclass(frozen=True)
class Choice:
    """The chosen candidate, whether it is under the minimum, and the rest, ranked."""

    best: Measured
    below_min: bool
    others: tuple[Measured, ...]


def _key(item: Measured, min_px: int) -> tuple[bool, bool, float, int, int]:
    """The sort key: at-minimum first, then exact first, squarest, largest, source.

    Under the minimum the edition mark is ignored: the largest wins, as the spec says.
    """
    info = item.info
    at_min = info.short_side >= min_px
    squareness = (info.long_side - info.short_side) / info.long_side if at_min else 0.0
    return (
        not at_min,
        at_min and item.kind is MatchKind.EDITION,
        squareness,
        -info.pixels,
        SOURCE_ORDER.index(item.candidate.source),
    )


def choose(measured: Sequence[Measured], min_px: int) -> Choice | None:
    """Rank *measured*; None when there is nothing to choose."""
    if not measured:
        return None
    ranked = sorted(measured, key=lambda item: _key(item, min_px))
    best = ranked[0]
    return Choice(
        best=best, below_min=best.info.short_side < min_px, others=tuple(ranked[1:])
    )


def to_measure(
    matched: Sequence[tuple[Candidate, MatchKind]],
) -> tuple[tuple[Candidate, MatchKind], ...]:
    """At most `MAX_MEASURED_PER_SOURCE` matches per source, exact ones first."""
    kept: list[tuple[Candidate, MatchKind]] = []
    for source in SOURCE_ORDER:
        mine = [pair for pair in matched if pair[0].source is source]
        mine.sort(key=lambda pair: pair[1] is MatchKind.EDITION)
        kept.extend(mine[:MAX_MEASURED_PER_SOURCE])
    return tuple(kept)


def below_min_message(choice: Choice, min_px: int) -> str:
    """The sentence a below-minimum choice is reported with."""
    info = choice.best.info
    label: str = SOURCE_LABELS[choice.best.candidate.source]
    return f"no candidate at {min_px}; the largest is {info.width} by {info.height}, from {label}"
