"""Library-wide `--mode accept` over `ak_accept.accept_library` and `ts_accept`.

Holds the per-library identify-sweep lock, walks albums via
`ts_sweep_links.albums_and_links`, invokes `ts_accept.accept_album(..., layout=IDENTIFY_LAYOUT)`
in-process for each non-linked album, and formats closing text or JSON summaries.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import tis_located  # noqa: F401 - puts identify, sweep, album, and shared libs on path
import ak_accept
import ak_sweep_base
import run_lock
import ti_report
import tis_ledger
import ts_accept
import ts_sweep_links
from ak_accept import AcceptTally, AlbumAcceptOutcome
from ak_album import AcquireLock
from ti_proposal import IDENTIFY_LAYOUT, IDENTIFY_RUN_FOLDER

#: Indentation for structured `--json` accept output.
_JSON_INDENT: Final = 2
#: Dry-run hint printed at the end of a `--mode accept --dry-run` summary.
_DRY_RUN_HINT: Final = (
    "dry run only; re-run without --dry-run to archive and remove "
    f"{IDENTIFY_RUN_FOLDER}/"
)


@dataclass(frozen=True)
class AcceptWiring:
    """Injectable external seams for `run_accept_sweep`."""

    acquire_lock: AcquireLock
    now: Callable[[], datetime]
    environ: Mapping[str, str]
    delete: ak_accept.Delete | None = None


def real_accept_wiring() -> AcceptWiring:
    """Return production `AcceptWiring` bound to `run_lock`, UTC clock, and `os.environ`."""
    return AcceptWiring(
        acquire_lock=run_lock.acquire,
        now=lambda: datetime.now(UTC),
        environ=os.environ,
    )


def run_accept_sweep(
    library: Path,
    *,
    dry_run: bool,
    wiring: AcceptWiring,
    prog: str,
    emit: Callable[[str], None] | None,
    notice: Callable[[str], None],
) -> AcceptTally:
    """Accept (or preview accepting) `.tagsmith-identify/` folders across *library*."""
    ledger = tis_ledger.ledger_path(library, wiring.environ)
    lock = ak_sweep_base.lock_path(ledger)
    with ak_sweep_base.held(lock):
        albums = ts_sweep_links.albums_and_links(
            library,
            on_skip=lambda artist: notice(
                f"skipped artist {artist}: cannot list folder"
            ),
        )

        def _accept_one(album: Path) -> AlbumAcceptOutcome:
            report = ts_accept.accept_album(
                album,
                dry_run=dry_run,
                acquire_lock=wiring.acquire_lock,
                environ=wiring.environ,
                now=wiring.now(),
                delete=wiring.delete,
                layout=IDENTIFY_LAYOUT,
            )
            section: str | None = None
            if report.found and emit is not None:
                label = album.relative_to(library).as_posix()
                body = ti_report.format_accept(
                    report, album=album, json_out=False, prog=prog
                )
                section = f"{label}\n{body}\n"
            return AlbumAcceptOutcome(
                found=report.found,
                refusals=frozenset(report.refusals),
                errors=1 if report.error is not None else 0,
                section=section,
            )

        return ak_accept.accept_library(
            library,
            albums,
            _accept_one,
            apply=not dry_run,
            emit=emit,
            notice=notice,
        )


def format_accept_sweep_text(tally: AcceptTally) -> str:
    """Format *tally*'s closing library accept summary text."""
    return ak_accept.format_summary(tally, hint=_DRY_RUN_HINT)


def format_accept_sweep_json(library: Path, tally: AcceptTally) -> str:
    """Format *tally* as an indented UTF-8 JSON object."""
    payload = {
        "mode": "accept",
        "dry_run": not tally.apply,
        "library": str(library),
        "albums": tally.albums,
        "cleared": tally.cleared,
        "refused_albums": tally.refused_albums,
        "refused_by_reason": dict(sorted(tally.refused.items())),
        "no_run": tally.no_run,
        "skipped": tally.skipped,
        "errors": tally.errors,
    }
    return json.dumps(payload, indent=_JSON_INDENT, ensure_ascii=False) + "\n"
