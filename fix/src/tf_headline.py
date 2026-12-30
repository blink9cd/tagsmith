"""The line a finished Fix album row reads: what changed, then what is left.

Fix album's art step rewrites files and never the picture, so "art changed" beside a
suggestion to change the cover reads as a contradiction. These words say which kind of
change was made instead. Pure: it builds strings and never prints.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

import tf_located  # noqa: F401 - puts both halves and the shared libraries on sys.path
import ta_plan_fixes
from ta_apply import ArtApplyReport
from ts_records import OutcomeStatus

#: What a row says when no file changed.
NOTHING: Final = "Nothing changed"
#: What follows an art change that rewrote a cover's file.
_SAME_PICTURE: Final = "picture unchanged"
#: The counts that ask for a decision. A small mismatch is a suggestion instead, and a
#: cover over the size limit is fine as it is, so `shrink` is in neither.
_REVIEW: Final = (
    "square big",
    "proposed",
    "proposed big",
    "no cover found",
    "shared",
    "shared small",
    "shared small unfound",
    "small unfound",
)


def _count(number: int, singular: str, plural: str) -> str:
    """``1 error``, ``2 errors``."""
    return f"{number} {singular if number == 1 else plural}"


def art_words(art: ArtApplyReport | None, *, same_picture: bool) -> list[str]:
    """What the art step did, a few words for each kind of change.

    A strip proves its own pixels unchanged. Removing extra covers can leave another one
    as the album's, so that claims nothing unless *same_picture* says it was compared.
    """
    if art is None:
        return []
    done = {
        change
        for _path, outcome in art.outcomes
        if outcome.status is OutcomeStatus.CHANGED
        for change in outcome.consistency_changes
    }
    words = []
    if ta_plan_fixes.METADATA_STRIPPED in done:
        words.append("cover metadata removed")
    removed = any(change != ta_plan_fixes.METADATA_STRIPPED for change in done)
    if removed:
        words.append("extra covers removed")
    if words and (same_picture or not removed):
        words.append(_SAME_PICTURE)
    return words + [f"{s.name} added" for s in art.sidecars if not s.existed]


def left_over(counts: Mapping[str, int]) -> str:
    """The errors, what needs a decision, and the suggestions; empty for none."""
    review = sum(counts.get(name, 0) for name in _REVIEW)
    errors, square = counts.get("errors", 0), counts.get("square", 0)
    parts = [
        (errors, _count(errors, "error", "errors")),
        (review, f"{review} to review"),
        (square, _count(square, "suggestion", "suggestions")),
    ]
    return ", ".join(text for number, text in parts if number)


def headline(
    counts: Mapping[str, int], art: ArtApplyReport | None, *, same_picture: bool
) -> str:
    """``Cover metadata removed, picture unchanged. 1 suggestion``.

    *same_picture* is whether the run's before and after were proved one picture.
    """
    tags = counts["tags changed"]
    words = [_count(tags, "tag change", "tag changes")] if tags else []
    done = ", ".join(words + art_words(art, same_picture=same_picture)) or NOTHING
    if done.startswith(("cover ", "extra ")):
        done = done[0].upper() + done[1:]  # a sidecar's name keeps its own case
    left = left_over(counts)
    return f"{done}. {left}" if left else done
