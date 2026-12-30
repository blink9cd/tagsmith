"""Text and JSON formatters for `tagsmith identify-sweep` scan, find, and apply modes.

Pure formatters over `LibraryIdentifyScan`, `FindSweepReport`, and `ApplySweepReport`.
Text output passes through `ak_summary.report_text` so control characters in hostile
tags or folder names are escaped before reaching the terminal.
"""

from __future__ import annotations

import json
from typing import Final

import tis_located  # noqa: F401 - puts identify, sweep, album, and shared libs on path
import ak_summary
import tis_apply
import tis_find
import tis_scan

#: Indentation for structured `--json` output.
_JSON_INDENT: Final = 2
#: Hint printed after listing pending proposals.
_REVIEW_HINT: Final = (
    "Review per album: tagsmith identify --album <album> --mode apply --dry-run"
)


def _noun(count: int, singular: str, plural: str) -> str:
    """Return *singular* for 1, else *plural*."""
    return singular if count == 1 else plural


def _pending_rows(
    pending: tuple[tis_scan.PendingIdentifyProposal, ...],
) -> list[list[str]]:
    """Build table rows for pending identify proposals."""
    rows: list[list[str]] = []
    for item in pending:
        if item.error is not None:
            rows.append([item.album, ak_summary.EMPTY, ak_summary.EMPTY, item.error])
            continue
        release = (
            f"{item.top_artist} - {item.top_title}".strip(" -")
            if item.top_mbid
            else ak_summary.EMPTY
        )
        score = (
            f"{item.top_score:.3f}" if item.top_score is not None else ak_summary.EMPTY
        )
        state = (
            f"auto-pick ({item.auto_pick_mbid})"
            if item.auto_pick_mbid is not None
            else "review"
        )
        rows.append([item.album, release, score, state])
    return rows


def _serialize_pending(
    pending: tuple[tis_scan.PendingIdentifyProposal, ...],
) -> list[dict[str, object]]:
    """Serialize pending proposal entries for `--json` output."""
    return [
        {
            "album": item.album,
            "auto_pick_mbid": item.auto_pick_mbid,
            "candidate_count": item.candidate_count,
            "top_mbid": item.top_mbid,
            "top_artist": item.top_artist,
            "top_title": item.top_title,
            "top_score": item.top_score,
            "degraded_reason": item.degraded_reason,
            "error": item.error,
        }
        for item in pending
    ]


def format_scan_text(scan: tis_scan.LibraryIdentifyScan, *, prog: str) -> str:
    """Format an offline identify scan as text."""
    word = _noun(scan.albums_scanned, "album", "albums")
    lines = ak_summary.header_lines(
        prog, "scan", f"{scan.albums_scanned} {word} scanned", scan.library
    )
    if scan.missing_mbid_albums:
        lines.append("Albums missing or inconsistent MusicBrainz IDs:")
        for name in scan.missing_mbid_albums:
            lines.append(f"  {name}")
        lines.append("")
    if scan.pending_proposals:
        lines.append("Pending identify proposals:")
        rows = _pending_rows(scan.pending_proposals)
        lines.extend(
            ak_summary.table(
                ["#", "album", "top candidate", "score", "status"],
                rows,
                [""] * len(rows),
            )
        )
    else:
        lines.append("no pending proposals")
    if scan.errors:
        lines.append("")
        lines.append("Errors:")
        lines.extend(f"  {err}" for err in scan.errors)
    lines.append("")
    lines.append(
        ak_summary.counts_line(
            ("scanned", scan.albums_scanned),
            ("identified", scan.identified_count),
            ("missing mbids", scan.missing_mbid_count),
            ("pending", scan.pending_count),
            ("skipped", scan.albums_skipped),
            ("errors", len(scan.errors)),
        )
    )
    return ak_summary.report_text(lines)


def format_scan_json(scan: tis_scan.LibraryIdentifyScan) -> str:
    """Format an offline identify scan as indented UTF-8 JSON."""
    payload = {
        "mode": "scan",
        "library": str(scan.library),
        "rules_digest": scan.rules_digest,
        "albums_scanned": scan.albums_scanned,
        "albums_skipped": scan.albums_skipped,
        "identified_count": scan.identified_count,
        "missing_mbid_count": scan.missing_mbid_count,
        "pending_count": scan.pending_count,
        "identified_albums": list(scan.identified_albums),
        "missing_mbid_albums": list(scan.missing_mbid_albums),
        "pending_proposals": _serialize_pending(scan.pending_proposals),
        "errors": list(scan.errors),
    }
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"


def format_find_text(report: tis_find.FindSweepReport, *, prog: str) -> str:
    """Format a find sweep report as text."""
    word = _noun(report.visited, "album", "albums")
    lines = ak_summary.header_lines(
        prog, "find", f"{report.visited} {word} visited", report.library
    )
    if report.pending:
        lines.append("Pending identify proposals:")
        rows = _pending_rows(report.pending)
        lines.extend(
            ak_summary.table(
                ["#", "album", "top candidate", "score", "status"],
                rows,
                [""] * len(rows),
            )
        )
        lines.extend(["", _REVIEW_HINT])
    else:
        lines.append("no pending proposals")
    lines.append("")
    lines.append(
        ak_summary.counts_line(
            ("proposed", report.proposed),
            ("auto-pick ready", report.auto_pick_ready),
            ("already identified", report.already_identified),
            ("nothing found", report.nothing_found),
            ("failed", len(report.errors)),
            ("skipped done", report.skipped),
            ("skipped linked", report.linked),
            ("remaining", report.remaining),
            ("stop", report.stop.value),
        )
    )
    lines.extend(f"error: {error}" for error in report.errors)
    return ak_summary.report_text(lines)


def format_find_json(report: tis_find.FindSweepReport) -> str:
    """Format a find sweep report as indented UTF-8 JSON."""
    payload = {
        "mode": "find",
        "library": str(report.library),
        "rules_digest": report.rules_digest,
        "ledger": str(report.ledger),
        "visited": report.visited,
        "skipped": report.skipped,
        "linked": report.linked,
        "proposed": report.proposed,
        "auto_pick_ready": report.auto_pick_ready,
        "already_identified": report.already_identified,
        "nothing_found": report.nothing_found,
        "remaining": report.remaining,
        "stop": report.stop.value,
        "errors": list(report.errors),
        "ledger_problems": list(report.ledger_problems),
        "pending": _serialize_pending(report.pending),
    }
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"


def format_apply_text(report: tis_apply.ApplySweepReport, *, prog: str) -> str:
    """Format an offline apply sweep report as text."""
    label = "apply (dry run)" if report.dry_run else "apply"
    word = _noun(len(report.visited), "album", "albums")
    lines = ak_summary.header_lines(
        prog, label, f"{len(report.visited)} {word} visited", report.library
    )
    if report.visited:
        rows = [
            [
                visit.album,
                visit.status.value,
                str(visit.changed),
                str(visit.errors),
                visit.run_id or ak_summary.EMPTY,
            ]
            for visit in report.visited
        ]
        lines.extend(
            ak_summary.table(
                ["#", "album", "status", "changed", "errors", "run"],
                rows,
                [""] * len(rows),
            )
        )
        lines.append("")
    lines.append(
        ak_summary.counts_line(
            ("visited", len(report.visited)),
            ("skipped done", report.skipped_done),
            ("skipped no proposal", report.skipped_no_proposal),
            ("skipped ambiguous", report.skipped_ambiguous),
            ("skipped linked", report.skipped_linked),
            ("remaining", report.remaining),
            ("stop", report.stop.value),
        )
    )
    lines.extend(f"error: {error}" for error in report.errors)
    return ak_summary.report_text(lines)


def format_apply_json(report: tis_apply.ApplySweepReport) -> str:
    """Format an offline apply sweep report as indented UTF-8 JSON."""
    payload = {
        "mode": "apply",
        "dry_run": report.dry_run,
        "library": str(report.library),
        "rules_digest": report.rules_digest,
        "ledger": str(report.ledger),
        "albums_total": report.albums_total,
        "skipped_done": report.skipped_done,
        "skipped_no_proposal": report.skipped_no_proposal,
        "skipped_ambiguous": report.skipped_ambiguous,
        "skipped_linked": report.skipped_linked,
        "remaining": report.remaining,
        "stop": report.stop.value,
        "errors": list(report.errors),
        "ledger_problems": list(report.ledger_problems),
        "changed_list_error": report.changed_list_error,
        "visited": [
            {
                "album": visit.album,
                "status": visit.status.value,
                "rules_digest": visit.rules_digest,
                "run_id": visit.run_id,
                "changed": visit.changed,
                "unchanged": visit.unchanged,
                "errors": visit.errors,
                "exit_code": visit.exit_code,
                "recorded_at": visit.recorded_at,
            }
            for visit in report.visited
        ],
    }
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"
