"""The report of `tagsmith fix`: its counts, the text and JSON forms, and its exit code.

The counts line names each field as the Dock app's manifest reads it, in this order:
``tags changed``, ``art changed``, ``errors``, ``shrink``, ``square``, ``square big``,
``proposed``, ``proposed big``, ``no cover found``, ``shared``, ``shared small``,
``shared small unfound``, ``coverless``, ``small unfound``, then the undo state the
caller measured. The JSON report keys each field by the same name. Pure: it builds
strings and never prints.
"""

from __future__ import annotations

import dataclasses
import json
from typing import Final

import tf_located  # noqa: F401 - puts both halves and the shared libraries on sys.path
import ak_exit
import ak_summary
import ta_find
import tf_headline
import tf_record
import tf_steps
from ak_layout import ToolLayout
from ta_apply import ArtApplyReport
from ta_layout import ART_LAYOUT, ART_RUN_FOLDER, PREVIEWS_DIR, PROPOSAL_DIR
from ta_scan import ArtCheck
from ta_types import CropKind
from tf_steps import FixReport
from ts_layout import TAGSMITH_LAYOUT
from ts_records import OutcomeStatus
from ts_run import ApplyReport

#: Counts-line fields, as (name, value) pairs.
Counts = tuple[tuple[str, int], ...]
#: Where find writes its proposal and step 4 its previews, relative to the album.
PROPOSAL_PATH: Final = f"{ART_RUN_FOLDER}/{PROPOSAL_DIR}/"
PREVIEWS_PATH: Final = f"{ART_RUN_FOLDER}/{PREVIEWS_DIR}/"
#: Find's outcomes that found no cover to propose.
_NOT_FOUND: Final = frozenset(
    {ta_find.FindOutcome.NOTHING_FOUND, ta_find.FindOutcome.NO_QUERY}
)
#: The four shared-cover fields, in the counts line's order.
SHARED_FIELDS: Final = ("shared", "shared small", "shared small unfound", "coverless")
#: The scan's findings that say the tracks do not all carry the common cover.
_DISAGREE: Final = frozenset({ArtCheck.MISSING, ArtCheck.TRACKS_DIFFER})
#: Indent of the JSON report, as the halves' reports are written.
_JSON_INDENT: Final = 2


def _status_count(
    report: ApplyReport | ArtApplyReport | None, status: OutcomeStatus
) -> int:
    """How many of *report*'s tracks ended with *status*; none without a report."""
    if report is None:
        return 0
    return sum(outcome.status is status for _path, outcome in report.outcomes)


def _half_errors(report: FixReport) -> int:
    """Both halves' errors: their tracks' and their run-level ones (record, sidecar)."""
    run_level = []
    if report.tags is not None:
        run_level.append(report.tags.record_error)
    if report.art is not None:
        art = report.art
        run_level += [art.record_error, art.sidecar_error, art.proposal_error]
    tracks = sum(
        _status_count(half, OutcomeStatus.ERROR) for half in (report.tags, report.art)
    )
    return tracks + sum(text is not None for text in run_level)


def error_count(report: FixReport) -> int:
    """Track and step errors across every step."""
    return _half_errors(report) + len(report.step_errors)


def _art_changed(art: ArtApplyReport | None) -> int:
    """The tracks the art half changed, and 1 more when it wrote the sidecar."""
    if art is None:
        return 0
    return _status_count(art, OutcomeStatus.CHANGED) + int(bool(art.sidecars))


def _proposed(find: ta_find.FindReport | None) -> tuple[int, int]:
    """``proposed`` and ``proposed big``: one picture, or a big mismatch's two."""
    if find is None or find.proposal is None:
        return 0, 0
    big = find.proposal.crop is CropKind.CENTER
    return int(not big), int(big)


def _find_unfound(report: FixReport) -> bool:
    """True when find found no cover: nothing found, no query, or the step failed."""
    if report.record.find == tf_steps.STEP_ERROR:
        return True
    return report.find is not None and report.find.outcome in _NOT_FOUND


def _shared_counts(report: FixReport) -> Counts:
    """``shared``, ``shared small``, ``shared small unfound`` and ``coverless``.

    Read from the scan taken after the art step, whose fixes change no track's
    picture, so a disagreement between the tracks is still there to see. Only a
    common cover an image reader measured can be shared: an unreadable one counts as
    no cover (``coverless``). One under the minimum is split by find's outcome, a
    failed find counting as one that found nothing. With no scan (the album could not
    be read after the art step) all four are 0.
    """
    scan, find = report.scan, report.find
    if scan is None:
        return tuple((name, 0) for name in SHARED_FIELDS)
    readable = scan.info is not None
    disagree = readable and any(scan.has(c) for c in _DISAGREE)
    small = disagree and scan.has(ArtCheck.UNDER_MIN)
    found = find is not None and find.proposal is not None
    unfound = _find_unfound(report)
    values = (disagree and not small, small and found, small and unfound)
    coverless = not readable
    return tuple(zip(SHARED_FIELDS, map(int, (*values, coverless)), strict=True))


def _small_unfound(report: FixReport, shared: Counts) -> bool:
    """True when the one cover the tracks agree on is under the minimum, none found.

    ``shared small unfound`` holds the same finding for tracks that disagree, so the two
    are never both 1. As there, a failed find counts as one that found nothing.
    """
    scan = report.scan
    if scan is None or not scan.has(ArtCheck.UNDER_MIN):
        return False
    return _find_unfound(report) and not dict(shared)["shared small unfound"]


def _no_cover_found(report: FixReport) -> bool:
    """True when find ran and found none for an album with no cover of its own.

    A cover that is only too small is counted by ``shared small unfound`` or ``small
    unfound`` instead, so one problem is counted, and shown for review, once.
    """
    find, scan = report.find, report.scan
    if find is None or find.outcome not in _NOT_FOUND:
        return False
    return scan is None or not scan.has(ArtCheck.UNDER_MIN)


def fix_counts(report: FixReport) -> Counts:
    """The counts line's fields before the undo state, in the manifest's order."""
    scan, find, square = report.scan, report.find, report.record.square
    proposed, proposed_big = _proposed(find)
    shared = _shared_counts(report)
    return (
        ("tags changed", _status_count(report.tags, OutcomeStatus.CHANGED)),
        ("art changed", _art_changed(report.art)),
        ("errors", error_count(report)),
        ("shrink", int(scan is not None and scan.has(ArtCheck.OVER_LIMIT))),
        ("square", int(square == tf_steps.SMALL_MISMATCH)),
        ("square big", int(square == tf_steps.BIG_MISMATCH)),
        ("proposed", proposed),
        ("proposed big", proposed_big),
        ("no cover found", int(_no_cover_found(report))),
        *shared,
        ("small unfound", int(_small_unfound(report, shared))),
    )


def _run_line(label: str, layout: ToolLayout, run_id: str | None) -> list[str]:
    """``<label>: <run folder>/<run id>/`` for a run a step made; nothing for none."""
    return [] if run_id is None else [f"{label}: {layout.run_folder_name}/{run_id}/"]


def _tail(report: FixReport) -> list[str]:
    """The lines after the table: the runs, find, the previews, and every error."""
    record = report.record
    lines = _run_line("tags run", TAGSMITH_LAYOUT, record.tags_run)
    lines += _run_line("art run", ART_LAYOUT, record.art_run)
    lines.append(f"find: {record.find}")
    if report.find is not None and report.find.proposal is not None:
        lines.append(f"proposal written to {PROPOSAL_PATH}")
    if record.square is not None:
        lines.append(f"square: {record.square}")
    if report.previews:
        lines.append(
            f"previews written to {PREVIEWS_PATH}: {', '.join(report.previews)}"
        )
    lines += [f"error: {e.step}: {e.message}" for e in report.step_errors]
    if report.record_error is not None:
        lines.append(f"record error: {report.record_error}")
    return lines


def format_text(
    report: FixReport, *, prog: str, counts_suffix: Counts = (), result: bool = False
) -> str:
    """*report* as the text report, its counts line ending with *counts_suffix*.

    With *result*, the line then ends with `tf_headline.headline`, for the Dock app's row.
    """
    tracks = report.record.tracks
    count = f"{len(tracks)} track{'' if len(tracks) == 1 else 's'}"
    lines = ak_summary.header_lines(prog, "run", count, report.album)
    rows = [[t.path, t.tags, t.art, t.outcome] for t in tracks]
    lines += ak_summary.table(
        ["#", "track", "tags", "art", "outcome"], rows, [""] * len(rows)
    )
    lines += [
        "",
        f"fix record: {tf_record.record_folder(report.run_dir)}",
        *_tail(report),
    ]
    counts = fix_counts(report)
    line = ak_summary.counts_line(*counts, *counts_suffix)
    if result:
        media = report.record.media
        same = media is not None and media.before == media.after
        words = tf_headline.headline(dict(counts), report.art, same_picture=same)
        line += f" · result {words}"
    lines += ["", line]
    return ak_summary.report_text(lines)


def format_json(report: FixReport, *, counts_suffix: Counts = ()) -> str:
    """*report* as JSON: the record, the counts (with *counts_suffix*), and the errors."""
    counts = (*fix_counts(report), *counts_suffix)
    payload = {
        "mode": "fix",
        "album": str(report.album),
        "record_dir": tf_record.record_folder(report.run_dir),
        "record": tf_record.record_dict(report.record),
        "counts": dict(counts),
        "previews": list(report.previews),
        "step_errors": [dataclasses.asdict(e) for e in report.step_errors],
        "record_error": report.record_error,
    }
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"


def _record_lost(report: FixReport) -> bool:
    """True when the fix's record, or either half's manifest, could not be written."""
    halves = (report.tags, report.art)
    return report.record_error is not None or any(
        half is not None and half.record_error is not None for half in halves
    )


def exit_code(report: FixReport) -> int:
    """The fix's exit code: a lost record, then an interrupt, then any error."""
    if _record_lost(report):
        return ak_exit.EXIT_RECORD_NOT_WRITTEN
    if report.interrupted:
        return ak_exit.EXIT_INTERRUPTED
    return ak_exit.EXIT_TRACK_ERRORS if error_count(report) else ak_exit.EXIT_OK
