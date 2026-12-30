"""Text and JSON reports for the art sweep's scan and find modes.

Pure formatters over `LibraryArtScan` and `FindSweepReport`. The apply mode reuses the
tag sweep's formatters, since the apply report has the same shape. Every printed line
goes through `ak_summary.report_text`, so a hostile tag cannot smuggle a control
character onto the terminal.
"""

from __future__ import annotations

import json
from typing import Final

import tas_located  # noqa: F401 - puts the art and tag halves and album_kit on sys.path
import ak_summary
import tas_find
import tas_scan

#: Indentation for structured `--json` output.
_JSON_INDENT: Final = 2
#: What the owner runs to confirm one album's proposal.
_CONFIRM_HINT: Final = (
    "Confirm per album: tagsmith art --album <album> --mode apply --cover candidate"
)


def _noun(count: int, singular: str, plural: str) -> str:
    """*singular* for one, else *plural*."""
    return singular if count == 1 else plural


def format_scan_text(scan: tas_scan.LibraryArtScan, *, prog: str) -> str:
    """The scan as text: a table of checks with example albums, then the errors."""
    word = _noun(scan.albums_scanned, "album", "albums")
    lines = ak_summary.header_lines(
        prog, "scan", f"{scan.albums_scanned} {word} scanned", scan.library
    )
    if scan.checks:
        rows = [[c.check, str(c.albums), ", ".join(c.examples)] for c in scan.checks]
        lines.extend(
            ak_summary.table(
                ["#", "check", "albums", "examples"], rows, [""] * len(rows)
            )
        )
    else:
        lines.append("no findings")
    lines.append("")
    lines.append(
        ak_summary.counts_line(
            ("scanned", scan.albums_scanned),
            ("skipped", scan.albums_skipped),
            ("find would search", len(scan.find_albums)),
            ("errors", len(scan.errors)),
        )
    )
    lines.extend(scan.errors)
    return ak_summary.report_text(lines)


def format_scan_json(scan: tas_scan.LibraryArtScan) -> str:
    """The scan as an indented JSON object."""
    payload = {
        "mode": "scan",
        "library": str(scan.library),
        "rules_digest": scan.rules_digest,
        "albums_scanned": scan.albums_scanned,
        "albums_skipped": scan.albums_skipped,
        "checks": [
            {"check": c.check, "albums": c.albums, "examples": list(c.examples)}
            for c in scan.checks
        ],
        "find_albums": list(scan.find_albums),
        "errors": list(scan.errors),
    }
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"


def _pending_rows(report: tas_find.FindSweepReport) -> list[list[str]]:
    """One row per album awaiting confirmation."""
    rows = []
    for p in report.pending:
        if p.error is not None:
            rows.append([p.album, ak_summary.EMPTY, ak_summary.EMPTY, p.error])
            continue
        size = f"{p.width} by {p.height}"
        mark = f"{p.kind}, under the minimum" if p.below_min else p.kind
        rows.append([p.album, p.source or "your own image", size, mark])
    return rows


def format_find_text(report: tas_find.FindSweepReport, *, prog: str) -> str:
    """The find sweep as text: the albums awaiting confirmation, errors, and counts."""
    word = _noun(report.visited, "album", "albums")
    lines = ak_summary.header_lines(
        prog, "find", f"{report.visited} {word} searched", report.library
    )
    if report.pending:
        lines.append("Albums awaiting a confirmation:")
        rows = _pending_rows(report)
        lines.extend(
            ak_summary.table(
                ["#", "album", "source", "size", "match"], rows, [""] * len(rows)
            )
        )
        lines.extend(["", _CONFIRM_HINT])
    else:
        lines.append("no pending proposals")
    lines.append("")
    lines.append(
        ak_summary.counts_line(
            ("proposed", report.proposed),
            ("not needed", report.not_needed),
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


def format_find_json(report: tas_find.FindSweepReport) -> str:
    """The find sweep as an indented JSON object."""
    payload = {
        "mode": "find",
        "library": str(report.library),
        "rules_digest": report.rules_digest,
        "ledger": str(report.ledger),
        "visited": report.visited,
        "skipped": report.skipped,
        "linked": report.linked,
        "proposed": report.proposed,
        "not_needed": report.not_needed,
        "nothing_found": report.nothing_found,
        "remaining": report.remaining,
        "stop": report.stop.value,
        "errors": list(report.errors),
        "notes": list(report.notes),
        "ledger_problems": list(report.ledger_problems),
        "pending": [
            {
                "album": p.album,
                "source": p.source,
                "width": p.width,
                "height": p.height,
                "kind": p.kind,
                "below_min": p.below_min,
                "error": p.error,
            }
            for p in report.pending
        ],
    }
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"
