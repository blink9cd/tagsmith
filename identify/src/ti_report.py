"""Text and JSON reports for every `tagsmith identify` mode. Pure: never prints.

Text output goes through `ak_summary` so every line and table cell passes
`stdio_utf8.spell_unsafe`. JSON holds only metadata, counts, and status lines — never
API keys or raw audio bytes. Prune reuses `ts_report` directly.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import ti_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ak_summary
import ik_models
import ti_proposal
import ts_report
from ti_apply import IdentifyApplyReport
from ti_proposal import IDENTIFY_RUN_FOLDER, PROPOSAL_DIR, IdentifyProposal
from ts_accept import AcceptReport
from ts_records import OutcomeStatus
from ts_undo import UndoReport

#: Default program name rendered in text report headers.
DEFAULT_PROG: Final = "tagsmith identify"
_JSON_INDENT: Final = 2
_PROPOSAL_PATH: Final = f"{IDENTIFY_RUN_FOLDER}/{PROPOSAL_DIR}"


def _json_text(payload: dict[str, object]) -> str:
    """Serialize *payload* as indented UTF-8 JSON ending with a newline."""
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"


def _plural(count: int, noun: str) -> str:
    """Format ``1 track`` or ``3 tracks``."""
    return f"{count} {noun}{'' if count == 1 else 's'}"


def format_scan(
    album: Path,
    probes: Sequence[ik_models.TrackProbe],
    *,
    has_consistent_mbids: bool,
    json_out: bool,
    prog: str = DEFAULT_PROG,
) -> str:
    """Format read-only `scan` output showing current track tags and MBID state."""
    if json_out:
        return _json_text(
            {
                "mode": "scan",
                "album": str(album),
                "track_count": len(probes),
                "has_consistent_mbids": has_consistent_mbids,
                "tracks": [probe.to_dict() for probe in probes],
            }
        )
    lines = ak_summary.header_lines(prog, "scan", _plural(len(probes), "track"), album)
    state = "consistent" if has_consistent_mbids else "missing or inconsistent"
    lines.append(f"MusicBrainz IDs: {state}")
    lines.append("")
    rows = [
        [
            probe.path,
            probe.title or ak_summary.EMPTY,
            probe.artist or ak_summary.EMPTY,
            f"{probe.duration_seconds:.1f}s"
            if probe.duration_seconds is not None
            else ak_summary.EMPTY,
            "yes" if (probe.mb_album_id and probe.mb_recording_id) else "no",
        ]
        for probe in probes
    ]
    lines += ak_summary.table(
        ["#", "track", "title", "artist", "duration", "mbids"], rows, [""] * len(rows)
    )
    lines += [
        "",
        ak_summary.counts_line(
            ("tracks", len(probes)),
            ("consistent_mbids", int(has_consistent_mbids)),
        ),
    ]
    return ak_summary.report_text(lines)


def format_dismiss(
    album: Path, *, dismissed: bool, json_out: bool, prog: str = DEFAULT_PROG
) -> str:
    """Format `find --dismiss` output."""
    if json_out:
        return _json_text({"mode": "find", "album": str(album), "dismissed": dismissed})
    lines = ak_summary.header_lines(prog, "find --dismiss", "proposal", album)
    lines.append(
        f"dismissed pending proposal in {_PROPOSAL_PATH}"
        if dismissed
        else "no pending proposal to dismiss"
    )
    return ak_summary.report_text(lines)


def _diff_summary(diff: ti_proposal.TrackDiff) -> str:
    """Render concise before -> after summary for one `TrackDiff`."""
    parts: list[str] = []
    for label, before, after in (
        ("title", diff.title_before, diff.title_after),
        ("artist", diff.artist_before, diff.artist_after),
        ("album", diff.album_before, diff.album_after),
        ("track", diff.track_number_before, diff.track_number_after),
        ("disc", diff.disc_number_before, diff.disc_number_after),
        ("date", diff.date_before, diff.date_after),
        ("genre", diff.genre_before, diff.genre_after),
    ):
        if before != after:
            parts.append(f"{label}: {before!r} -> {after!r}")
    return "; ".join(parts) if parts else ak_summary.EMPTY


def format_find(
    album: Path,
    proposal: IdentifyProposal,
    *,
    json_out: bool,
    prog: str = DEFAULT_PROG,
) -> str:
    """Format `find` proposal output with ranked candidates and per-track diffs."""
    if json_out:
        payload: dict[str, object] = {"mode": "find", "album": str(album)}
        payload.update(proposal.to_dict())
        return _json_text(payload)
    count = _plural(len(proposal.candidates), "candidate")
    lines = ak_summary.header_lines(prog, "find", count, album)
    if proposal.degraded_reason:
        lines.append(f"degraded: {proposal.degraded_reason}")
    if proposal.auto_pick_mbid:
        lines.append(f"auto-pick: {proposal.auto_pick_mbid}")
    if not proposal.candidates:
        lines.append("no matching releases found")
        return ak_summary.report_text(lines)
    rows = [
        [
            f"{idx}{'*' if idx == proposal.selected_index else ''}",
            f"{cand.score:.3f}",
            f"{cand.artist} - {cand.title}",
            f"{cand.date or '?'} / {cand.country or '?'} / {cand.media_format or '?'}",
            str(cand.track_count or len(cand.tracks)),
            cand.mbid,
        ]
        for idx, cand in enumerate(proposal.candidates)
    ]
    lines += ak_summary.table(
        ["#", "idx", "score", "release", "edition", "tracks", "mbid"],
        rows,
        [""] * len(rows),
    )
    if proposal.diffs:
        lines.append("")
        lines.append("Selected candidate track diffs:")
        diff_rows = [[d.path, _diff_summary(d)] for d in proposal.diffs]
        lines += ak_summary.table(
            ["#", "track", "changes"], diff_rows, [""] * len(diff_rows)
        )
    lines.append("")
    lines.append(f"saved: {_PROPOSAL_PATH}/{ti_proposal.PROPOSAL_RECORD}")
    lines.append(f"next: {prog} --mode apply --album <album> --dry-run")
    return ak_summary.report_text(lines)


def format_apply(
    report: IdentifyApplyReport,
    *,
    json_out: bool,
    prog: str = DEFAULT_PROG,
    counts_suffix: tuple[tuple[str, int], ...] = (),
) -> str:
    """Format `apply` (or `--dry-run`) output as text or JSON."""
    if json_out:
        return _json_text(
            {
                "mode": "apply",
                "dry_run": report.dry_run,
                "album": str(report.album),
                "run_id": report.run_id,
                "release_mbid": report.release.mbid,
                "refusal": report.refusal,
                "interrupted": report.interrupted,
                "record_error": report.record_error,
                "not_reached": list(report.not_reached),
                "renamed": [{"from": src, "to": dst} for src, dst in report.renamed],
                "proposal_cleared": report.proposal_cleared,
                "tracks": [
                    {
                        "path": rel,
                        "status": (
                            "would change"
                            if report.dry_run
                            and outcome.status is OutcomeStatus.CHANGED
                            else outcome.status.value
                        ),
                        "changes": list(outcome.changes),
                        "error": outcome.error,
                    }
                    for rel, outcome in report.outcomes
                ],
            }
        )
    label = "apply (dry run)" if report.dry_run else "apply"
    total = len(report.outcomes) + len(report.not_reached)
    lines = ak_summary.header_lines(prog, label, _plural(total, "track"), report.album)
    if report.refusal is not None:
        lines.append(f"refused: {report.refusal}")
    rows: list[list[str]] = []
    changed = unchanged = errors = 0
    for rel, outcome in report.outcomes:
        if outcome.status is OutcomeStatus.CHANGED:
            changed += 1
        elif outcome.status is OutcomeStatus.UNCHANGED:
            unchanged += 1
        else:
            errors += 1
        status = (
            "would change"
            if report.dry_run and outcome.status is OutcomeStatus.CHANGED
            else outcome.status.value
        )
        detail = outcome.error or "; ".join(outcome.changes) or ak_summary.EMPTY
        rows.append([rel, status, detail])
    for rel in report.not_reached:
        rows.append([rel, ak_summary.NOT_REACHED, ak_summary.EMPTY])
    if rows:
        lines += ak_summary.table(
            ["#", "track", "status", "details"], rows, [""] * len(rows)
        )
    if report.record_error is not None:
        lines.append(f"record error: {report.record_error}")
    if report.proposal_cleared:
        lines.append(f"cleared {_PROPOSAL_PATH}")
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


def format_undo(
    report: UndoReport,
    *,
    album: Path,
    json_out: bool,
    prog: str = DEFAULT_PROG,
    counts_suffix: tuple[tuple[str, int], ...] = (),
) -> str:
    """Format `undo` output through `ts_report`."""
    if json_out:
        return ts_report.format_undo_json(report, album=album)
    return ts_report.format_undo_text(
        report, album=album, prog=prog, counts_suffix=counts_suffix
    )


def format_accept(
    report: AcceptReport, *, album: Path, json_out: bool, prog: str = DEFAULT_PROG
) -> str:
    """Format `accept` output through `ts_report`, naming `.tagsmith-identify`."""
    if json_out:
        return ts_report.format_accept_json(report, album=album)
    text = ts_report.format_accept_text(
        report, album=album, prog=prog, run_folder=IDENTIFY_RUN_FOLDER
    )
    extra = [
        f"{'would discard' if report.dry_run else 'discarded'} the pending proposal"
        for entry in report.discarded
        if entry == PROPOSAL_DIR
    ]
    return text + ak_summary.report_text(extra)
