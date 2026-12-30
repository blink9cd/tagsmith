"""Identify Dock dispatch argv builders and JSON-summarized album finder."""

from __future__ import annotations

import functools
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Final, TextIO

import td_compound
import td_rules_codec  # noqa: F401 - bootstraps album/src, art/src, and shared libs
import ak_summary
import ts_undo_state

#: Album-scoped identify dispatch modes shown under **More**.
IDENTIFY_ITEM_MODES: Final[tuple[str, ...]] = (
    "identify-album",
    "review-identify",
    "undo-identify",
)
#: Library-scoped identify dispatch modes shown under **Library**.
_IDENTIFY_GLOBAL_SPECS: Final[Mapping[str, tuple[tuple[str, ...], bool]]] = {
    "identify-scan-library": (("--mode", "scan"), False),
    "identify-find-library": (("--mode", "find"), False),
    "identify-restart-sweep": (("--mode", "find", "--restart"), False),
    "identify-auto-apply": (("--mode", "apply", "--auto-apply"), True),
}
#: All library-scoped identify dispatch modes (including the loopback review UI).
IDENTIFY_GLOBAL_MODES: Final[tuple[str, ...]] = (
    "identify-scan-library",
    "identify-find-library",
    "review-identify-library",
    "identify-restart-sweep",
    "identify-auto-apply",
)


def identify_item_argv(
    mode: str,
    item: Path,
    *,
    python: str = sys.executable,
    script: Path,
) -> tuple[list[str], bool]:
    """Build ``tagsmith.py identify`` argv for *mode* and return ``(argv, supports_refresh)``."""
    if mode == "undo-identify":
        return (
            [
                python,
                str(script),
                "identify",
                "--mode",
                "undo",
                "--album",
                str(item),
                "--pending",
                "--progress-lines",
            ],
            True,
        )
    raise ValueError(f"unsupported album identify dispatch mode: {mode}")


def identify_global_argv(
    mode: str,
    library: Path,
    *,
    python: str = sys.executable,
    script: Path,
) -> tuple[list[str], bool]:
    """Build ``tagsmith.py identify-sweep`` argv and return ``(argv, supports_refresh)``."""
    spec = _IDENTIFY_GLOBAL_SPECS.get(mode)
    if spec is None:
        raise ValueError(f"unsupported library identify dispatch mode: {mode}")
    extra, supports_refresh = spec
    return (
        [
            python,
            str(script),
            "identify-sweep",
            "--library",
            str(library),
            *extra,
        ],
        supports_refresh,
    )


def _parse_json_dict(text: str) -> dict[str, object] | None:
    """Parse *text* as a JSON object, returning None if empty or malformed."""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _undo_suffix(album: Path) -> tuple[tuple[str, int], ...]:
    """Return the undo-state suffix for *album*, logging read errors to stderr."""
    return ts_undo_state.undo_state_suffix(
        album,
        prog="tagsmith dock",
        notice=lambda line: print(line, file=sys.stderr),
    )


def run_identify_album(
    item: Path,
    *,
    script: Path,
    python: str = sys.executable,
    capture_runner: td_compound.CaptureRunner | None = None,
    undo_suffix_fn: td_compound.UndoSuffixFn = _undo_suffix,
    out: TextIO | None = None,
) -> int:
    """Run ``identify --mode find --album <item> --json`` and print a Dock summary line."""
    runner = (
        functools.partial(
            td_compound.capture_argv,
            timeout_s=td_compound.FIND_COVER_TIMEOUT_S,
            stop_grace_s=td_compound.STOP_GRACE_120_S,
        )
        if capture_runner is None
        else capture_runner
    )
    code, stdout = runner(
        [
            python,
            str(script),
            "identify",
            "--mode",
            "find",
            "--album",
            str(item),
            "--json",
        ]
    )
    payload = _parse_json_dict(stdout)
    if code != 0 and payload is None:
        return code
    raw_cands = payload.get("candidates") if payload else None
    count = len(raw_cands) if isinstance(raw_cands, list) else 0
    auto_pick = int(bool(payload and payload.get("auto_pick_mbid")))
    degraded = int(bool(payload and payload.get("degraded_reason")))
    review = int(payload is not None and auto_pick == 0)
    if code == 0 and payload is None:
        print("identify-album: invalid JSON output", file=sys.stderr)
        code = 1
    suffix = undo_suffix_fn(item)
    stream = sys.stdout if out is None else out
    print(
        ak_summary.counts_line(
            ("candidates", count),
            ("auto-pick", auto_pick),
            ("degraded", degraded),
            ("review", review),
            *suffix,
        ),
        file=stream,
    )
    return code


def resolve_global_argv(
    mode: str, library: Path, *, script: Path
) -> tuple[list[str], bool] | None:
    """Build argv for sweep, health, or identify library modes, or None otherwise."""
    import td_health
    import td_scan

    if mode in td_health.HEALTH_GLOBAL_MODES:
        return td_health.health_global_argv(mode, library, script=script)
    if mode in IDENTIFY_GLOBAL_MODES:
        return identify_global_argv(mode, library, script=script)
    if mode in td_scan.SWEEP_MODES:
        return td_scan.sweep_argv(mode, library, script=script)
    return None


def resolve_item_argv(
    mode: str, item: Path, *, script: Path
) -> tuple[list[str], bool] | None:
    """Build argv for health or identify item modes, or None otherwise."""
    import td_health

    if mode in td_health.HEALTH_ITEM_MODES:
        return td_health.health_item_argv(mode, item, script=script)
    if mode in IDENTIFY_ITEM_MODES:
        return identify_item_argv(mode, item, script=script)
    return None
