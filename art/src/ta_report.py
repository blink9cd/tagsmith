"""Text and JSON reports for every art mode. Pure: builds strings and never prints.

Text goes through `ak_summary`, so every line and table cell passes `spell_unsafe`.
JSON holds names, numbers, and sentences only: never image bytes, and nothing that
could carry a token (no report type holds one). Prune reuses the tag half's formatter
unchanged, and accept adds one line per discarded proposal.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_summary
import ta_proposal
import ts_report
from ta_apply import ArtApplyReport
from ta_find import FindOutcome, FindReport
from ta_layout import ART_RUN_FOLDER, PREVIEWS_DIR, PROPOSAL_DIR
from ta_scan import AlbumScan
from ta_types import SOURCE_LABELS, CropKind, MatchKind
from ta_undo import ArtUndoReport
from ts_accept import AcceptReport
from ts_records import OutcomeStatus


#: The program name reports carry when the caller names none.
DEFAULT_PROG: Final = "tagsmith art"
_JSON_INDENT: Final = 2
_PROPOSAL_PATH: Final = f"{ART_RUN_FOLDER}/{PROPOSAL_DIR}"
_PREVIEWS_PATH: Final = f"{ART_RUN_FOLDER}/{PREVIEWS_DIR}"


def _json_text(payload: dict[str, object]) -> str:
    """Serialize *payload* as indented UTF-8 JSON ending with a newline."""
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"


def _plural(count: int, noun: str) -> str:
    """``3 tracks``, ``1 track``."""
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _cover_json(scan: AlbumScan) -> dict[str, object] | None:
    """The measured cover as numbers, or None."""
    info = scan.info
    if info is None:
        return None
    return {
        "format": info.format.value,
        "width": info.width,
        "height": info.height,
        "bytes": info.byte_size,
        "has_icc": info.has_icc,
        "has_metadata": info.has_metadata,
    }


def _square_json(scan: AlbumScan) -> dict[str, object] | None:
    """The squaring plan as numbers, or None."""
    plan = scan.square
    if plan is None:
        return None
    return {
        "kind": plan.kind.value,
        "side": plan.side,
        "big_mismatch": plan.big_mismatch,
    }


def _cover_line(scan: AlbumScan) -> str:
    """One sentence about the album's cover."""
    info = scan.info
    if info is None:
        return "cover: no front cover" if scan.cover is None else "cover: unreadable"
    return (
        f"cover: {info.width} by {info.height} {info.format.value.upper()}, "
        f"{info.byte_size} bytes"
    )


def _scan_text(scan: AlbumScan, prog: str) -> str:
    """The text report of `scan`."""
    count = _plural(len(scan.art.tracks), "track")
    lines = ak_summary.header_lines(prog, "scan", count, scan.art.album)
    lines += [_cover_line(scan), ""]
    if scan.findings:
        rows = [[f.check.value, f.detail] for f in scan.findings]
        lines += ak_summary.table(["#", "check", "details"], rows, [""] * len(rows))
    else:
        lines.append("no findings")
    lines += [
        "",
        ak_summary.counts_line(
            ("tracks", len(scan.art.tracks)), ("findings", len(scan.findings))
        ),
    ]
    return ak_summary.report_text(lines)


def format_scan(scan: AlbumScan, *, json_out: bool, prog: str = DEFAULT_PROG) -> str:
    """Format *scan* as a text report, or as JSON when *json_out*."""
    if not json_out:
        return _scan_text(scan, prog)
    return _json_text(
        {
            "mode": "scan",
            "album": str(scan.art.album),
            "needs_find": scan.needs_find,
            "cover": _cover_json(scan),
            "square": _square_json(scan),
            "sidecars": [s.name for s in scan.art.sidecars],
            "tracks": [
                {
                    "path": t.rel_path,
                    "pictures": len(t.pictures),
                    "error": t.error,
                }
                for t in scan.art.tracks
            ],
            "findings": [
                {"check": f.check.value, "detail": f.detail} for f in scan.findings
            ],
        }
    )


def _image_names(proposal: ta_proposal.Proposal) -> list[str]:
    """The proposal's image file names (derived when the record holds none)."""
    if proposal.images:
        return [image.name for image in proposal.images]
    if proposal.crop is CropKind.CENTER:
        return [
            ta_proposal.image_name(CropKind.CENTER),
            ta_proposal.image_name(CropKind.SPLIT),
        ]
    return [ta_proposal.image_name(proposal.crop)]


def _proposal_lines(report: FindReport, prog: str) -> list[str]:
    """The lines announcing a written proposal."""
    proposal = report.proposal
    assert proposal is not None  # the caller checked the outcome
    label = SOURCE_LABELS[proposal.source] if proposal.source else "your own image"
    edition = " (another edition)" if proposal.kind is MatchKind.EDITION else ""
    names = _image_names(proposal)
    lines = [
        f"proposal: {label}: {proposal.album} by {proposal.artist}{edition}, "
        f"{proposal.width} by {proposal.height}",
        *(f"  written to {_PROPOSAL_PATH}/{name}" for name in names),
    ]
    if report.below_min:
        lines.append(report.below_min)
    if len(names) > 1:
        lines.append("  the cover is a big mismatch: add --crop center or --crop split")
    if proposal.others:
        lines.append(f"{_plural(len(proposal.others), 'other candidate')} recorded")
    lines.append(f"next: {prog} --mode apply --cover candidate")
    return lines


_OUTCOME_LINES: Final = {
    FindOutcome.NOT_NEEDED: "the cover is fine: nothing to find (use --force to search)",
    FindOutcome.NOTHING_FOUND: "nothing found",
    FindOutcome.NO_QUERY: "no search: the tracks name no album artist and album",
}


def _find_text(report: FindReport, prog: str) -> str:
    """The text report of `find`."""
    lines = ak_summary.header_lines(prog, "find", report.outcome.value, report.album)
    if report.outcome is FindOutcome.PROPOSED:
        lines += _proposal_lines(report, prog)
    else:
        lines.append(_OUTCOME_LINES[report.outcome])
    lines += [f"note: {note}" for note in report.notes]
    return ak_summary.report_text(lines)


def _proposal_json(report: FindReport) -> dict[str, object] | None:
    """The proposal as JSON-ready names and numbers, or None."""
    proposal = report.proposal
    if proposal is None:
        return None
    return {
        "source": proposal.source.value if proposal.source else None,
        "artist": proposal.artist,
        "album": proposal.album,
        "image_url": proposal.image_url,
        "kind": proposal.kind.value,
        "width": proposal.width,
        "height": proposal.height,
        "below_min": proposal.below_min,
        "crop": proposal.crop.value,
        "images": _image_names(proposal),
        "others": [
            {
                "source": o.source.value,
                "image_url": o.image_url,
                "width": o.width,
                "height": o.height,
                "kind": o.kind.value,
            }
            for o in proposal.others
        ],
    }


def format_find(report: FindReport, *, json_out: bool, prog: str = DEFAULT_PROG) -> str:
    """Format *report* as a text report, or as JSON when *json_out*."""
    if not json_out:
        return _find_text(report, prog)
    return _json_text(
        {
            "mode": "find",
            "album": str(report.album),
            "outcome": report.outcome.value,
            "below_min": report.below_min,
            "notes": list(report.notes),
            "proposal": _proposal_json(report),
        }
    )


def _apply_rows(report: ArtApplyReport) -> tuple[list[list[str]], int, int, int]:
    """Table rows and the changed, unchanged, and error counts."""
    if report.dry_run:
        rows = [
            [w.rel_path, "would change", "; ".join(w.changes)]
            for w in report.plan.writes
        ]
        return rows, len(rows), 0, 0
    changes = {w.rel_path: "; ".join(w.changes) for w in report.plan.writes}
    rows = []
    counts = {status: 0 for status in OutcomeStatus}
    for rel, outcome in report.outcomes:
        counts[outcome.status] += 1
        detail = outcome.error or changes.get(rel, "") or ak_summary.EMPTY
        rows.append([rel, outcome.status.value, detail])
    rows += [
        [rel, ak_summary.NOT_REACHED, ak_summary.EMPTY] for rel in report.not_reached
    ]
    return (
        rows,
        counts[OutcomeStatus.CHANGED],
        counts[OutcomeStatus.UNCHANGED],
        counts[OutcomeStatus.ERROR],
    )


def _apply_tail(report: ArtApplyReport) -> list[str]:
    """The lines after the table: sidecar, proposal, notes, and every error."""
    plan = report.plan
    lines: list[str] = []
    if plan.sidecar is not None:
        verb = "would write" if report.dry_run else "wrote"
        written = report.dry_run or bool(report.sidecars)
        if written:
            lines.append(f"sidecar: {verb} {plan.sidecar.name}")
    if report.proposal_consumed:
        lines.append("the proposal was applied and kept in the run folder")
    lines += [f"note: {note}" for note in plan.notes]
    if plan.previews and not report.dry_run:
        names = ", ".join(sorted(plan.previews))
        lines.append(f"previews written to {_PREVIEWS_PATH}: {names}")
    for label, text in (
        ("sidecar error", report.sidecar_error),
        ("proposal error", report.proposal_error),
        ("record error", report.record_error),
    ):
        if text is not None:
            lines.append(f"{label}: {text}")
    return lines


def _apply_text(
    report: ArtApplyReport, prog: str, counts_suffix: tuple[tuple[str, int], ...]
) -> str:
    """The text report of `apply`, its counts line ending with *counts_suffix*."""
    rows, changed, unchanged, errors = _apply_rows(report)
    label = "apply (dry run)" if report.dry_run else "apply"
    lines = ak_summary.header_lines(
        prog, label, _plural(len(rows), "track"), report.album
    )
    if rows:
        lines += ak_summary.table(
            ["#", "track", "status", "details"], rows, [""] * len(rows)
        )
    elif report.plan.refusal is not None:
        lines.append("nothing was changed: the plan was refused")
    elif not report.plan.needs_change:
        lines.append("nothing to change")
    lines += _apply_tail(report)
    verb = "would change" if report.dry_run else "changed"
    lines += [
        "",
        ak_summary.counts_line(
            (verb, changed),
            ("unchanged", unchanged),
            ("errors", errors),
            *counts_suffix,
        ),
    ]
    return ak_summary.report_text(lines)


def format_apply(
    report: ArtApplyReport,
    *,
    json_out: bool,
    prog: str = DEFAULT_PROG,
    counts_suffix: tuple[tuple[str, int], ...] = (),
) -> str:
    """Format *report* as a text report, or as JSON when *json_out*.

    *counts_suffix* adds fields to the end of the text report's counts line
    (``--progress-lines`` passes the undo state); the JSON report never carries it.
    """
    if not json_out:
        return _apply_text(report, prog, counts_suffix)
    plan = report.plan
    return _json_text(
        {
            "mode": "apply",
            "dry_run": report.dry_run,
            "album": str(report.album),
            "run_id": report.run_id,
            "refusal": plan.refusal,
            "notes": list(plan.notes),
            "sidecar": plan.sidecar.name if plan.sidecar else None,
            "interrupted": report.interrupted,
            "record_error": report.record_error,
            "sidecar_error": report.sidecar_error,
            "proposal_error": report.proposal_error,
            "proposal_consumed": report.proposal_consumed,
            "not_reached": list(report.not_reached),
            "sidecars": [
                {"name": s.name, "existed": s.existed} for s in report.sidecars
            ],
            "tracks": _apply_tracks_json(report),
        }
    )


def _apply_tracks_json(report: ArtApplyReport) -> list[dict[str, object]]:
    """Each track's status (a run) or planned changes (a dry run)."""
    if report.dry_run:
        return [
            {"path": w.rel_path, "status": "would change", "changes": list(w.changes)}
            for w in report.plan.writes
        ]
    changes = {w.rel_path: list(w.changes) for w in report.plan.writes}
    return [
        {
            "path": rel,
            "status": outcome.status.value,
            "changes": changes.get(rel, []),
            "error": outcome.error,
        }
        for rel, outcome in report.outcomes
    ]


def format_undo(
    report: ArtUndoReport,
    *,
    album: Path,
    json_out: bool,
    prog: str = DEFAULT_PROG,
    counts_suffix: tuple[tuple[str, int], ...] = (),
) -> str:
    """Format *report* as the tag half's undo report plus the sidecars' lines.

    The counts line's ``errors`` counts sidecar errors as well as track errors.
    *counts_suffix* adds fields to the end of the text report's counts line
    (``--progress-lines`` passes the undo state); the JSON report never carries it.
    """
    sidecars = report.sidecars
    if json_out:
        doc: dict[str, object] = json.loads(
            ts_report.format_undo_json(report.tracks, album=album)
        )
        doc["sidecar_notes"] = list(sidecars.notes)
        doc["sidecar_errors"] = list(sidecars.errors)
        doc["media_error"] = report.media_error
        return _json_text(doc)
    text = ts_report.format_undo_text(
        report.tracks,
        album=album,
        prog=prog,
        counts_suffix=counts_suffix,
        other_errors=len(sidecars.errors),
    )
    extra = [f"sidecar: {note}" for note in sidecars.notes]
    extra += [f"sidecar error: {error}" for error in sidecars.errors]
    if report.media_error is not None:
        extra.append(f"cover pictures not saved: {report.media_error}")
    return text + ak_summary.report_text(extra)


def format_accept(
    report: AcceptReport, *, album: Path, json_out: bool, prog: str = DEFAULT_PROG
) -> str:
    """Format *report* with the tag half's formatter, plus a line per discarded entry."""
    if json_out:
        return ts_report.format_accept_json(report, album=album)
    text = ts_report.format_accept_text(
        report, album=album, prog=prog, run_folder=ART_RUN_FOLDER
    )
    return text + ak_summary.report_text(
        _discard_line(entry, dry_run=report.dry_run) for entry in report.discarded
    )


def _discard_line(entry: str, *, dry_run: bool) -> str:
    """One line saying what accept discarded (or would), named by its folder."""
    verb = "would discard" if dry_run else "discarded"
    what = (
        "the refused plan's previews"
        if entry == PREVIEWS_DIR
        else "the pending proposal"
    )
    return f"{verb} {what}"
