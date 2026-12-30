"""Compound and JSON-summarized Dock actions dispatched via ``td_dispatch``.

Runs the multi-step or JSON-reporting Tagsmith actions that emit a single Dock summary
line after invoking one to three ``tagsmith.py`` subcommands:

- ``find-cover``: runs ``art --mode find --album <item> --force --json`` and emits
  ``proposed`` / ``proposed big`` / ``not found`` plus ``undo tags`` / ``undo art``.
- ``clear-backups``: runs ``identify --mode accept --json``, ``art --mode accept --json``,
  then ``album --mode accept --json`` (tolerating any half having no run folder) and emits
  ``cleared`` / ``refused`` / ``errors`` plus ``undo tags`` / ``undo art``.
- ``prune-backups``: runs ``identify --mode prune --json``, ``art --mode prune --json``,
  and ``album --mode prune --json`` and emits summed ``removed`` / ``kept`` / ``errors``
  plus ``undo tags`` / ``undo art``.
- ``clear-library-backups``: runs ``identify-sweep --mode accept --json``,
  ``art-sweep --mode accept --json``, then ``sweep --mode accept --json`` and emits
  summed ``cleared`` / ``refused`` / ``errors``.
"""

from __future__ import annotations

import functools
import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Final, TextIO

import td_rules_codec  # noqa: F401 - bootstraps album/src, art/src, and album_kit/src
import ak_summary
import ts_undo_state

#: Subprocess runner capturing stdout text and returning ``(exit_code, stdout)``.
CaptureRunner = Callable[[list[str]], tuple[int, str]]
#: Undo-state reader returning counts-line pairs (e.g. ``undo tags``, ``undo art``).
UndoSuffixFn = Callable[[Path], tuple[tuple[str, int], ...]]

#: Default timeout (seconds) for each step of 3-step 300s item compound calls.
ITEM_TIMEOUT_S: Final = 90.0
#: Default timeout (seconds) for single-step 600s ``find-cover`` calls.
FIND_COVER_TIMEOUT_S: Final = 580.0
#: Default timeout (seconds) for each step of 3-step 3600s library compound calls.
LIBRARY_TIMEOUT_S: Final = 1150.0
#: Grace wait (seconds) after SIGINT for 60s manifest actions (leaves 10s margin).
STOP_GRACE_60_S: Final = 50.0
#: Grace wait (seconds) after SIGINT for 120s manifest actions (leaves 10s margin).
STOP_GRACE_120_S: Final = 110.0
#: Seconds to wait after killing a timed-out child process.
_KILL_WAIT_S: Final = 5.0


def kill_process_group(pid: int, fallback_kill: Callable[[], None]) -> None:
    """Kill process *pid* and, on POSIX, its whole process group."""
    if sys.platform != "win32":  # pragma: no branch - one platform per run
        try:  # pragma: only-on posix
            os.killpg(pid, signal.SIGKILL)
            return
        except OSError:  # pragma: only-on posix - already exited
            pass
    fallback_kill()  # pragma: only-on win32


def interrupt_process_group(pid: int, fallback_terminate: Callable[[], None]) -> None:
    """Send ``SIGINT`` to *pid*'s process group on POSIX, or *fallback_terminate* on win32."""
    if sys.platform != "win32":  # pragma: no branch - one platform per run
        try:  # pragma: only-on posix
            os.killpg(pid, signal.SIGINT)
            return
        except OSError:  # pragma: only-on posix - already exited
            return
    fallback_terminate()  # pragma: only-on win32


def capture_argv(
    argv: list[str],
    *,
    timeout_s: float = ITEM_TIMEOUT_S,
    stop_grace_s: float = STOP_GRACE_60_S,
) -> tuple[int, str]:
    """Run *argv* with stdout captured and stderr inherited; return ``(code, stdout)``."""
    proc = subprocess.Popen(
        argv,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=(sys.platform != "win32"),
    )
    try:
        stdout, _ = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        kill_process_group(proc.pid, proc.kill)
        try:
            proc.communicate(timeout=_KILL_WAIT_S)
        except subprocess.TimeoutExpired:
            pass
        return 124, ""
    except KeyboardInterrupt:
        interrupt_process_group(proc.pid, proc.terminate)
        try:
            proc.communicate(timeout=stop_grace_s)
        except subprocess.TimeoutExpired:
            kill_process_group(proc.pid, proc.kill)
            try:
                proc.communicate(timeout=_KILL_WAIT_S)
            except subprocess.TimeoutExpired:
                pass
        raise
    return proc.returncode, stdout


def _parse_json_dict(text: str) -> dict[str, object] | None:
    """Parse *text* as a JSON object, or return None on empty/malformed output."""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _int_field(payload: dict[str, object], key: str) -> int:
    """Read an integer field from *payload*, defaulting to 0 if absent or non-int."""
    value = payload.get(key, 0)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _undo_suffix(album: Path) -> tuple[tuple[str, int], ...]:
    """Return the undo-state counts suffix for *album*, logging any read error to stderr."""
    return ts_undo_state.undo_state_suffix(
        album,
        prog="tagsmith dock",
        notice=lambda line: print(line, file=sys.stderr),
    )


def _emit_line(line: str, out: TextIO | None) -> None:
    """Write one summary *line* to *out* (defaulting to ``sys.stdout``)."""
    stream = sys.stdout if out is None else out
    print(line, file=stream)


def run_find_cover(
    item: Path,
    *,
    script: Path,
    python: str = sys.executable,
    capture_runner: CaptureRunner | None = None,
    undo_suffix_fn: UndoSuffixFn = _undo_suffix,
    out: TextIO | None = None,
) -> int:
    """Run ``art --mode find --album <item> --force --json`` and print a Dock summary."""
    runner = (
        functools.partial(
            capture_argv,
            timeout_s=FIND_COVER_TIMEOUT_S,
            stop_grace_s=STOP_GRACE_120_S,
        )
        if capture_runner is None
        else capture_runner
    )
    argv = [
        python,
        str(script),
        "art",
        "--mode",
        "find",
        "--album",
        str(item),
        "--force",
        "--json",
    ]
    code, stdout = runner(argv)
    if code != 0:
        return code
    payload = _parse_json_dict(stdout)
    if payload is None:
        print("find-cover: invalid JSON output", file=sys.stderr)
        return 1
    proposed = 0
    proposed_big = 0
    not_found = 0
    outcome = payload.get("outcome")
    if outcome == "proposed":
        proposal = payload.get("proposal")
        images = proposal.get("images") if isinstance(proposal, dict) else None
        crop = proposal.get("crop") if isinstance(proposal, dict) else None
        if (isinstance(images, list) and len(images) > 1) or crop in (
            "center",
            "split",
        ):
            proposed_big = 1
        else:
            proposed = 1
    elif outcome == "nothing_found":
        not_found = 1
    suffix = undo_suffix_fn(item)
    _emit_line(
        ak_summary.counts_line(
            ("proposed", proposed),
            ("proposed big", proposed_big),
            ("not found", not_found),
            *suffix,
        ),
        out,
    )
    return 0


def _accept_half(label: str, code: int, stdout: str) -> tuple[int, int, int, int]:
    """Tally one half of ``clear-backups``: ``(cleared, refused, errors, exit_code)``."""
    payload = _parse_json_dict(stdout)
    if payload is None:
        if code == 0:
            print(f"clear-backups ({label}): invalid JSON output", file=sys.stderr)
            return 0, 0, 1, 1
        return 0, 0, 1, code
    if payload.get("refused"):
        refusals = payload.get("refusals")
        detail = (
            "; ".join(str(r) for r in refusals)
            if isinstance(refusals, list) and refusals
            else "refused"
        )
        print(f"clear-backups ({label}): refused: {detail}", file=sys.stderr)
        return 0, 1, 0, code if code != 0 else 2
    error = payload.get("error")
    if error:
        print(f"clear-backups ({label}): error: {error}", file=sys.stderr)
        return 0, 0, 1, code if code != 0 else 1
    if code != 0:
        return 0, 0, 1, code
    return (1, 0, 0, 0) if payload.get("found") else (0, 0, 0, 0)


def run_clear_backups(
    item: Path,
    *,
    script: Path,
    python: str = sys.executable,
    capture_runner: CaptureRunner | None = None,
    undo_suffix_fn: UndoSuffixFn = _undo_suffix,
    out: TextIO | None = None,
) -> int:
    """Run ``identify``, ``art``, and ``album`` accept on *item* and summarize."""
    runner = (
        functools.partial(capture_argv, timeout_s=ITEM_TIMEOUT_S)
        if capture_runner is None
        else capture_runner
    )
    cleared = 0
    refused = 0
    errors = 0
    exit_code = 0
    # Clear identify and art before album: sibling backup folders share .tagsmith/lock,
    # so album accept removes .tagsmith/ completely only once siblings are gone.
    for label, subcommand in (
        ("identify", "identify"),
        ("art", "art"),
        ("tags", "album"),
    ):
        argv = [
            python,
            str(script),
            subcommand,
            "--mode",
            "accept",
            "--album",
            str(item),
            "--json",
        ]
        code, stdout = runner(argv)
        c, r, e, rc = _accept_half(label, code, stdout)
        cleared += c
        refused += r
        errors += e
        if exit_code == 0 and rc != 0:
            exit_code = rc
    suffix = undo_suffix_fn(item)
    _emit_line(
        ak_summary.counts_line(
            ("cleared", cleared),
            ("refused", refused),
            ("errors", errors),
            *suffix,
        ),
        out,
    )
    return exit_code


def run_prune_backups(
    item: Path,
    *,
    script: Path,
    python: str = sys.executable,
    capture_runner: CaptureRunner | None = None,
    undo_suffix_fn: UndoSuffixFn = _undo_suffix,
    out: TextIO | None = None,
) -> int:
    """Run ``identify``, ``art``, and ``album`` prune on *item* and summarize."""
    runner = (
        functools.partial(capture_argv, timeout_s=ITEM_TIMEOUT_S)
        if capture_runner is None
        else capture_runner
    )
    removed = 0
    kept = 0
    errors = 0
    exit_code = 0
    for subcommand in ("identify", "art", "album"):
        argv = [
            python,
            str(script),
            subcommand,
            "--mode",
            "prune",
            "--album",
            str(item),
            "--json",
        ]
        code, stdout = runner(argv)
        payload = _parse_json_dict(stdout)
        if payload is not None:
            removed += _int_field(payload, "removed")
            kept += _int_field(payload, "kept")
            half_errors = _int_field(payload, "errors")
            errors += half_errors if half_errors > 0 or code == 0 else 1
        else:
            if code == 0:
                print(
                    f"prune-backups ({subcommand}): invalid JSON output",
                    file=sys.stderr,
                )
            errors += 1
        if exit_code == 0 and code != 0:
            exit_code = code
    suffix = undo_suffix_fn(item)
    _emit_line(
        ak_summary.counts_line(
            ("removed", removed),
            ("kept", kept),
            ("errors", errors),
            *suffix,
        ),
        out,
    )
    if exit_code != 0:
        return exit_code
    return 1 if errors > 0 else 0


def run_clear_library_backups(
    library: Path,
    *,
    script: Path,
    python: str = sys.executable,
    capture_runner: CaptureRunner | None = None,
    out: TextIO | None = None,
) -> int:
    """Run ``identify-sweep``, ``art-sweep``, and ``sweep`` accept and summarize."""
    runner = (
        functools.partial(
            capture_argv,
            timeout_s=LIBRARY_TIMEOUT_S,
            stop_grace_s=STOP_GRACE_120_S,
        )
        if capture_runner is None
        else capture_runner
    )
    cleared = 0
    refused = 0
    errors = 0
    exit_code = 0
    # Clear identify and art backups first so sweep accept removes .tagsmith/ cleanly.
    for subcommand in ("identify-sweep", "art-sweep", "sweep"):
        argv = [
            python,
            str(script),
            subcommand,
            "--mode",
            "accept",
            "--library",
            str(library),
            "--json",
        ]
        code, stdout = runner(argv)
        payload = _parse_json_dict(stdout)
        if payload is not None:
            cleared += _int_field(payload, "cleared")
            half_refused = _int_field(payload, "refused_albums")
            half_errors = _int_field(payload, "errors")
            refused += half_refused
            errors += half_errors
            if code != 0 and half_refused == 0 and half_errors == 0:
                errors += 1
        else:
            if code == 0:
                print(
                    f"clear-library-backups ({subcommand}): invalid JSON output",
                    file=sys.stderr,
                )
            errors += 1
        if exit_code == 0 and code != 0:
            exit_code = code
    _emit_line(
        ak_summary.counts_line(
            ("cleared", cleared),
            ("refused", refused),
            ("errors", errors),
        ),
        out,
    )
    if exit_code != 0:
        return exit_code
    return 1 if (refused > 0 or errors > 0) else 0
