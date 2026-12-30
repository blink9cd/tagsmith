"""Text-table and `--json` report formatters for tagsmith album modes.

Uses `ak_summary` for every text report so all lines and table cells pass through
`stdio_utf8.spell_unsafe`. The Entry 1B consistency findings, changes, renames, and
album notices come from `ts_report_consistency`. Pure: builds strings and never prints.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ak_summary
import ts_report_consistency as trc
from ak_accept import ACCEPTING_SUFFIX
from ts_accept import AcceptReport
from ts_inspect import TrackPlan
from ts_layout import FIX_FOLDER_NAME, RUN_FOLDER_NAME
from ts_prune import PruneReport
from ts_records import OutcomeStatus, TrackOutcome
from ts_run import ApplyReport, ScanReport
from ts_undo import UndoReport

#: Indentation used for `--json` output.
_JSON_INDENT = 2
#: The undo report's line for a run with no hash record (see `ts_undo`).
PREDATES_LINE = "this run predates the changed-since check"


def _json_text(payload: dict[str, object]) -> str:
    """Serialize *payload* as indented UTF-8 JSON ending with a newline."""
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"


def _plan_summary(plan: TrackPlan) -> tuple[str, str]:
    """Return ``(status, detail)`` table cells describing one `TrackPlan`."""
    parts: list[str] = []
    if plan.removed_keys:
        parts.append(f"remove {', '.join(plan.removed_keys)}")
    if plan.changed_checks:
        parts.append(f"fold {len(plan.changed_checks)} text value(s)")
    notices = [f.key for f in plan.field_findings if f.duplicate]
    if notices:
        parts.append(f"notice {', '.join(notices)}")
    unruled = [
        f.key
        for f in plan.field_findings
        if not f.duplicate and f.action.value == "unruled"
    ]
    if unruled:
        parts.append(f"unruled {', '.join(unruled)}")
    parts += trc.scan_detail_parts(plan)
    status = "dirty" if plan.needs_change else "clean"
    return status, "; ".join(parts) if parts else ak_summary.EMPTY


def format_scan_text(report: ScanReport, *, prog: str) -> str:
    """Format *report* as a human-readable scan table and closing counts."""
    count = f"{len(report.plans)} track{'s' if len(report.plans) != 1 else ''}"
    lines = ak_summary.header_lines(prog, "scan", count, report.album)
    rows: list[list[str]] = []
    notes: list[str] = []
    tracks = [(_rel(plan, report.album), plan) for plan in report.plans]
    for rel, plan in tracks:
        status, detail = _plan_summary(plan)
        rows.append([rel, status, detail])
        notes.append("")
    lines.extend(ak_summary.table(["#", "track", "status", "details"], rows, notes))
    lines.extend(trc.section("Consistency findings:", trc.finding_lines(tracks)))
    lines.extend(trc.section("Album notices:", trc.notice_lines(report.notices)))
    lines.append("")
    lines.append(
        ak_summary.counts_line(
            ("tracks", len(report.plans)),
            ("dirty", report.dirty_count),
            ("clean", report.clean_count),
        )
    )
    return ak_summary.report_text(lines)


def _rel(plan: TrackPlan, album: Path) -> str:
    """Return *plan*'s track path relative to *album*, as reports name it."""
    return plan.path.relative_to(album).as_posix()


def format_scan_json(report: ScanReport) -> str:
    """Format *report* as a structured JSON object."""
    tracks = [
        {
            "path": _rel(plan, report.album),
            "needs_change": plan.needs_change,
            "removed_keys": list(plan.removed_keys),
            "field_findings": [
                {
                    "key": f.key,
                    "action": f.action.value,
                    "duplicate": f.duplicate,
                    "sample": f.sample,
                }
                for f in plan.field_findings
            ],
            "char_changes": [
                {"frame_key": c.frame_key, "before": c.before, "after": c.after}
                for c in plan.changed_checks
            ],
            "consistency_findings": trc.items_json(trc.plan_items(plan)),
            "rename_to": trc.rename_target(plan),
        }
        for plan in report.plans
    ]
    return _json_text(
        {
            "mode": "scan",
            "album": str(report.album),
            "rules_digest": report.rules_digest,
            "dirty_tracks": report.dirty_count,
            "clean_tracks": report.clean_count,
            "notices": list(report.notices),
            "tracks": tracks,
        }
    )


def _outcome_detail(outcome: TrackOutcome) -> str:
    """Summarize one `TrackOutcome` for a table cell."""
    if outcome.status is OutcomeStatus.ERROR:
        return outcome.error or "error"
    if outcome.status is OutcomeStatus.UNCHANGED:
        return ak_summary.EMPTY
    parts: list[str] = []
    if outcome.removed_frames:
        parts.append(f"removed {', '.join(outcome.removed_frames)}")
    if outcome.char_changes:
        parts.append(f"folded {len(outcome.char_changes)} text value(s)")
    parts += trc.outcome_detail_parts(outcome)
    return "; ".join(parts) if parts else ak_summary.EMPTY


def format_apply_text(
    report: ApplyReport,
    *,
    prog: str,
    counts_suffix: tuple[tuple[str, int], ...] = (),
) -> str:
    """Format *report* as a human-readable apply (or dry-run) table and counts.

    *counts_suffix* adds fields to the end of the counts line (``--progress-lines``
    passes the undo state); with none, the line is the three apply counts alone.
    """
    label = "apply (dry run)" if report.dry_run else "apply"
    total = len(report.outcomes) + len(report.not_reached)
    count = f"{total} track{'s' if total != 1 else ''}"
    lines = ak_summary.header_lines(prog, label, count, report.album)
    rows: list[list[str]] = []
    notes: list[str] = []
    for rel, outcome in report.outcomes:
        status = (
            "would change"
            if report.dry_run and outcome.status is OutcomeStatus.CHANGED
            else outcome.status.value
        )
        rows.append([rel, status, _outcome_detail(outcome)])
        notes.append("")
    for rel in report.not_reached:
        rows.append([rel, ak_summary.NOT_REACHED, ak_summary.EMPTY])
        notes.append("")
    lines.extend(ak_summary.table(["#", "track", "status", "details"], rows, notes))
    lines.extend(trc.section("Consistency changes:", trc.change_lines(report.outcomes)))
    unfixed = trc.finding_lines(_apply_plans(report), only_unfixed=True)
    lines.extend(trc.section("Reported, not fixed:", unfixed))
    lines.extend(trc.section("Album notices:", trc.notice_lines(report.notices)))
    lines.append("")
    changed = sum(o.status is OutcomeStatus.CHANGED for _, o in report.outcomes)
    unchanged = sum(o.status is OutcomeStatus.UNCHANGED for _, o in report.outcomes)
    errors = sum(o.status is OutcomeStatus.ERROR for _, o in report.outcomes)
    changed_label = "would change" if report.dry_run else "changed"
    lines.append(
        ak_summary.counts_line(
            (changed_label, changed),
            ("unchanged", unchanged),
            ("errors", errors),
            *counts_suffix,
        )
    )
    return ak_summary.report_text(lines)


def _apply_plans(report: ApplyReport) -> list[tuple[str, TrackPlan]]:
    """Return (album-relative path, plan) for each track *report* inspected."""
    return [(_rel(plan, report.album), plan) for plan in report.plans]


def format_apply_json(report: ApplyReport) -> str:
    """Format *report* as a structured JSON object."""
    plans = dict(_apply_plans(report))
    renamed = dict(report.renamed)
    tracks = [
        {
            "path": rel,
            "status": outcome.status.value,
            "removed_frames": list(outcome.removed_frames),
            "char_changes": [
                {"frame_key": c.frame_key, "before": c.before, "after": c.after}
                for c in outcome.char_changes
            ],
            "consistency_changes": list(outcome.consistency_changes),
            "consistency_findings": trc.items_json(trc.plan_items(plans[rel])),
            "renamed_to": renamed.get(rel),
            "error": outcome.error,
        }
        for rel, outcome in report.outcomes
    ]
    return _json_text(
        {
            "mode": "apply",
            "dry_run": report.dry_run,
            "album": str(report.album),
            "run_id": report.run_id,
            "rules_digest": report.rules_digest,
            "interrupted": report.interrupted,
            "record_error": report.record_error,
            "not_reached": list(report.not_reached),
            "notices": list(report.notices),
            "tracks": tracks,
        }
    )


def format_undo_text(
    report: UndoReport,
    *,
    album: Path,
    prog: str,
    counts_suffix: tuple[tuple[str, int], ...] = (),
    other_errors: int = 0,
) -> str:
    """Format *report* as a human-readable undo table and closing counts.

    *counts_suffix* adds fields to the end of the counts line (``--progress-lines``
    passes the undo state); with none, the line is the four undo counts alone.
    *other_errors* adds failures outside the track table (the art half's sidecars)
    to the line's ``errors`` count, so it agrees with the exit code.
    """
    total = len(report.results) + len(report.not_reached)
    count = f"{total} track{'s' if total != 1 else ''}"
    lines = ak_summary.header_lines(prog, f"undo {report.run_id}", count, album)
    rows: list[list[str]] = []
    notes: list[str] = []
    for item in report.results:
        detail = item.error or item.note or ak_summary.EMPTY
        rows.append([item.path, item.status.value, detail])
        notes.append("")
    for rel in report.not_reached:
        rows.append([rel, ak_summary.NOT_REACHED, ak_summary.EMPTY])
        notes.append("")
    lines.extend(ak_summary.table(["#", "track", "status", "details"], rows, notes))
    lines.append("")
    if report.predates_check:
        lines.append(PREDATES_LINE)
    lines.append(
        ak_summary.counts_line(
            ("undone", report.undone_count),
            ("unchanged", report.unchanged_count),
            ("already undone", report.already_undone_count),
            ("errors", report.error_count + other_errors),
            *counts_suffix,
        )
    )
    return ak_summary.report_text(lines)


def format_undo_json(report: UndoReport, *, album: Path) -> str:
    """Format *report* as a structured JSON object."""
    return _json_text(
        {
            "mode": "undo",
            "album": str(album),
            "run_id": report.run_id,
            "newest": report.newest,
            "interrupted": report.interrupted,
            "record_error": report.record_error,
            "not_reached": list(report.not_reached),
            "predates_check": report.predates_check,
            "tracks": [
                {
                    "path": item.path,
                    "status": item.status.value,
                    "error": item.error,
                    "note": item.note,
                }
                for item in report.results
            ],
        }
    )


def _prune_rows(
    report: PruneReport,
) -> Iterator[tuple[str, str, str | None, str | None]]:
    """Each row's name, outcome, detail, and error: the runs, then the fix records."""
    for run in report.rows:
        verdict = run.verdict
        yield verdict.name, verdict.outcome.value, verdict.detail, run.error
    for fix in report.fixes:
        name = f"{FIX_FOLDER_NAME}/{fix.name}"
        yield name, fix.outcome.value, fix.detail, fix.error


def format_prune_text(report: PruneReport, *, album: Path, prog: str) -> str:
    """Format *report* as a human-readable prune table and closing counts."""
    label = "prune (dry run)" if report.dry_run else "prune"
    if not report.rows and not report.fixes:
        lines = ak_summary.header_lines(prog, label, "no runs", album)
        lines.append("no runs to prune")
        return ak_summary.report_text(lines)
    count = f"{len(report.rows)} run{'s' if len(report.rows) != 1 else ''}"
    if report.fixes:
        plural = "s" if len(report.fixes) != 1 else ""
        count += f", {len(report.fixes)} fix record{plural}"
    lines = ak_summary.header_lines(prog, label, count, album)
    rows: list[list[str]] = []
    notes: list[str] = []
    for name, outcome, kept_why, error in _prune_rows(report):
        rows.append([name, outcome, error or kept_why or ak_summary.EMPTY])
        notes.append("")
    lines.extend(ak_summary.table(["#", "run", "outcome", "details"], rows, notes))
    lines.append("")
    removed_label = "would remove" if report.dry_run else "removed"
    lines.append(
        ak_summary.counts_line(
            (removed_label, report.removed),
            ("kept", report.kept),
            ("errors", report.errors),
        )
    )
    return ak_summary.report_text(lines)


def format_prune_json(report: PruneReport, *, album: Path) -> str:
    """Format *report* as a structured JSON object."""
    return _json_text(
        {
            "mode": "prune",
            "dry_run": report.dry_run,
            "album": str(album),
            "removed": report.removed,
            "kept": report.kept,
            "errors": report.errors,
            "rows": [
                {"name": name, "outcome": outcome, "error": error, "detail": detail}
                for name, outcome, detail, error in _prune_rows(report)
            ],
        }
    )


def format_accept_text(
    report: AcceptReport,
    *,
    album: Path,
    prog: str,
    run_folder: str = RUN_FOLDER_NAME,
) -> str:
    """Format *report* as a human-readable accept summary.

    *run_folder* names the folder accept removes (the tag half's by default), so the
    art half's confirmation names its own.
    """
    leftover = f"{run_folder}{ACCEPTING_SUFFIX}"
    label = "accept (dry run)" if report.dry_run else "accept"
    if not report.found:
        lines = ak_summary.header_lines(prog, label, "no run folder", album)
        lines.append("no run folder to accept")
        return ak_summary.report_text(lines)
    count = f"{len(report.runs)} run{'s' if len(report.runs) != 1 else ''}"
    lines = ak_summary.header_lines(prog, label, count, album)
    if report.refused:
        for reason in report.refusals:
            lines.append(f"refused: {reason}")
        return ak_summary.report_text(lines)
    if report.dry_run:
        if report.runs or report.discarded:
            lines.append(
                f"would archive {len(report.runs)} manifest(s) and remove {run_folder}/"
            )
        else:
            lines.append(f"would remove leftover {leftover}")
    else:
        if report.records_dir is not None:
            lines.append(f"archived: {report.records_dir}")
        elif report.error is None:
            lines.append(f"removed leftover {leftover}")
        if report.error is not None:
            lines.append(f"error: {report.error}")
    if FIX_FOLDER_NAME in report.discarded:
        verb = "would discard" if report.dry_run else "discarded"
        lines.append(f"{verb} the fix records in {run_folder}/{FIX_FOLDER_NAME}/")
    return ak_summary.report_text(lines)


def format_accept_json(report: AcceptReport, *, album: Path) -> str:
    """Format *report* as a structured JSON object."""
    return _json_text(
        {
            "mode": "accept",
            "dry_run": report.dry_run,
            "album": str(album),
            "found": report.found,
            "refused": report.refused,
            "runs": list(report.runs),
            "refusals": list(report.refusals),
            "discarded": list(report.discarded),
            "records_dir": str(report.records_dir) if report.records_dir else None,
            "error": report.error,
        }
    )
