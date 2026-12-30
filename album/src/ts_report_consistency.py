"""Entry 1B pieces of the album reports: consistency findings, changes, and notices.

`ts_report` builds its scan and apply reports from these helpers, so the consistency
output stays in one place. A track's findings come from its `TrackConsistencyPlan`:
the per-track text checks, its share of the album checks, and the `tag_versions` plan,
flattened into `ConsistencyItem`s for both the text and the `--json` forms. Pure: builds
strings and plain data, never prints.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final

from ts_consistency import TrackConsistencyPlan
from ts_consistency_rules import CheckAction, ConsistencyCheck
from ts_inspect import TrackPlan
from ts_records import TrackOutcome

#: Indentation of every line inside a report section.
_INDENT: Final = "  "


@dataclass(frozen=True)
class ConsistencyItem:
    """One consistency finding about one track, whatever check produced it.

    `frame_key`, `before`, and `after` are None where the check has no single frame
    or value (a filename, or a `tag_versions` finding).
    """

    check: str
    action: str
    message: str
    frame_key: str | None = None
    before: str | None = None
    after: str | None = None


def _tag_version_items(plan: TrackConsistencyPlan) -> list[ConsistencyItem]:
    """Return the `tag_versions` findings, marked `fix` only when they are written."""
    action = CheckAction.FIX if plan.write_tag_version else CheckAction.REPORT
    return [
        ConsistencyItem(ConsistencyCheck.TAG_VERSIONS.value, action.value, message)
        for message in plan.tag_version.findings
    ]


def plan_items(plan: TrackPlan) -> tuple[ConsistencyItem, ...]:
    """Return every consistency finding about *plan*'s track, in check order."""
    consistency = plan.consistency
    if consistency is None:
        return ()
    items = [
        ConsistencyItem(
            f.check.value, f.action.value, f.message, f.frame_key, f.before, f.after
        )
        for f in consistency.text_findings
    ]
    items += [
        ConsistencyItem(
            f.check.value, f.action.value, f.message, f.frame_key, f.before, f.after
        )
        for f in consistency.album_findings
    ]
    return (*items, *_tag_version_items(consistency))


def items_json(items: Iterable[ConsistencyItem]) -> list[dict[str, str | None]]:
    """Return *items* as `--json` objects."""
    return [
        {
            "check": item.check,
            "action": item.action,
            "frame_key": item.frame_key,
            "before": item.before,
            "after": item.after,
            "message": item.message,
        }
        for item in items
    ]


def rename_target(plan: TrackPlan) -> str | None:
    """Return the filename *plan*'s opt-in rename would give the track, if any."""
    return plan.consistency.rename_to if plan.consistency is not None else None


def scan_detail_parts(plan: TrackPlan) -> list[str]:
    """Return the scan table's consistency detail cells for *plan*."""
    parts = []
    count = len(plan_items(plan))
    if count:
        parts.append(f"{count} consistency finding(s)")
    target = rename_target(plan)
    if target is not None:
        parts.append(f"rename to {target}")
    return parts


def outcome_detail_parts(outcome: TrackOutcome) -> list[str]:
    """Return the apply table's consistency detail cell for *outcome*."""
    count = len(outcome.consistency_changes)
    return [f"{count} consistency change(s)"] if count else []


def finding_lines(
    tracks: Sequence[tuple[str, TrackPlan]], *, only_unfixed: bool = False
) -> list[str]:
    """Return one line per finding, as ``<track>: <check> [<action>] <message>``.

    *only_unfixed* keeps the findings an apply leaves for the owner (report-only).
    """
    lines = []
    for rel, plan in tracks:
        for item in plan_items(plan):
            if only_unfixed and item.action == CheckAction.FIX.value:
                continue
            lines.append(f"{_INDENT}{rel}: {item.check} [{item.action}] {item.message}")
    return lines


def change_lines(outcomes: Sequence[tuple[str, TrackOutcome]]) -> list[str]:
    """Return one line per Entry 1B change, as ``<track>: <change>``."""
    return [
        f"{_INDENT}{rel}: {change}"
        for rel, outcome in outcomes
        for change in outcome.consistency_changes
    ]


def notice_lines(notices: Sequence[str]) -> list[str]:
    """Return one indented line per album-level notice."""
    return [f"{_INDENT}{notice}" for notice in notices]


def section(title: str, lines: Sequence[str]) -> list[str]:
    """Return a blank line, *title*, and *lines*; nothing when *lines* is empty."""
    return ["", title, *lines] if lines else []
