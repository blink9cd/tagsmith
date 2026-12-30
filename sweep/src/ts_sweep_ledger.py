"""Resumable JSONL sweep ledger codec (with `rules_digest`) over `ak_sweep_ledger`.

Records each visited or clean-skipped album under
``$XDG_STATE_HOME/tagsmith/sweep/ledger-<16hex>.jsonl`` along with the active
`rules_digest`. On resume, `completed_albums` treats an album as already done only when
its latest ledger record succeeded (`ok` or `clean`) under the *same* `rules_digest`,
so changing `rules.toml` automatically invalidates stale entries.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

import ts_sweep_located  # noqa: F401 - puts album and shared libraries on sys.path
import ak_state
import ak_sweep_ledger
from ak_sweep_ledger import LedgerLineError, count, field, member, optional
from ts_layout import TAGSMITH_LAYOUT

#: Current JSONL ledger schema version.
LEDGER_SCHEMA: Final = 1


class VisitStatus(StrEnum):
    """Outcome recorded for one album visit in the sweep ledger."""

    OK = "ok"
    CLEAN = "clean"
    TRACK_ERRORS = "track_errors"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    TIMED_OUT = "timed_out"
    #: The child ran cleanly but a fix the album still needs could not run (the art
    #: half's skipped strip), so a later sweep must plan the album again.
    HELD = "held_back"


#: Visit statuses considered complete when resuming under the same `rules_digest`.
_DONE_STATUSES: Final[frozenset[VisitStatus]] = frozenset(
    {VisitStatus.OK, VisitStatus.CLEAN}
)


@dataclass(frozen=True)
class VisitRecord:
    """One album visit line stored in the tagsmith sweep JSONL ledger."""

    album: str
    status: VisitStatus
    rules_digest: str
    run_id: str | None = None
    changed: int = 0
    unchanged: int = 0
    errors: int = 0
    exit_code: int | None = None
    recorded_at: str = ""
    schema: int = LEDGER_SCHEMA


def ledger_path(library: Path, environ: Mapping[str, str]) -> Path:
    """Return the sweep ledger file path for *library* under *environ*'s state dir."""
    return ak_sweep_ledger.ledger_path(library, TAGSMITH_LAYOUT, environ)


def encode_record(record: VisitRecord) -> str:
    """Serialize *record* as a single compact ASCII JSON line."""
    payload = {
        "schema": record.schema,
        "album": record.album,
        "status": record.status.value,
        "rules_digest": record.rules_digest,
        "run_id": record.run_id,
        "changed": record.changed,
        "unchanged": record.unchanged,
        "errors": record.errors,
        "exit_code": record.exit_code,
        "recorded_at": record.recorded_at,
    }
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def decode_record(line: str) -> VisitRecord:
    """Parse one JSONL *line* into a validated `VisitRecord` or raise `LedgerLineError`."""
    try:
        raw: object = json.loads(line)
    except (ValueError, RecursionError) as error:
        raise LedgerLineError(f"invalid JSON: {error}") from error
    if not isinstance(raw, dict):
        raise LedgerLineError("ledger line must be a JSON object")
    schema = field(raw, "schema", int)
    if schema != LEDGER_SCHEMA:
        raise LedgerLineError(f"unknown ledger schema: {schema!r}")
    return VisitRecord(
        album=field(raw, "album", str),
        status=member(field(raw, "status", str), VisitStatus),
        rules_digest=field(raw, "rules_digest", str),
        run_id=optional(raw, "run_id", str),
        changed=count(raw, "changed"),
        unchanged=count(raw, "unchanged"),
        errors=count(raw, "errors"),
        exit_code=optional(raw, "exit_code", int),
        recorded_at=field(raw, "recorded_at", str),
        schema=schema,
    )


def read_ledger(path: Path) -> tuple[tuple[VisitRecord, ...], tuple[str, ...]]:
    """Read and validate all records in *path*, returning ``(records, problems)``."""
    return ak_sweep_ledger.read_jsonl(path, decode_record)


def clear_ledger(path: Path) -> None:
    """Atomically reset *path* to an empty ledger file (mode ``0o600``)."""
    ak_state.write_state_file(path, b"")


def append_record(path: Path, record: VisitRecord) -> None:
    """Atomically append *record* to *path* unless it is already the last line."""
    ak_sweep_ledger.append_line_unless_last(path, encode_record(record))


def completed_albums(
    records: Sequence[VisitRecord], rules_digest: str
) -> frozenset[str]:
    """Return album names whose latest record is complete under *rules_digest*."""
    latest: dict[str, VisitRecord] = {}
    for record in records:
        latest[record.album] = record
    return frozenset(
        name
        for name, record in latest.items()
        if record.rules_digest == rules_digest and record.status in _DONE_STATUSES
    )
