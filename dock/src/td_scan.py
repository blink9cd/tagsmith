"""Read-only album scan and track-scoped Dock action helpers for ``td_dispatch``.

Provides:

- ``run_scan_album``: runs ``album --mode scan --json`` and ``art --mode scan --json``
  (read-only) on one album folder and prints a single Dock counts line:
  ``tags dirty <N> · art findings <N> · undo tags <0|1> · undo art <0|1>``.
- ``relative_track_path``: resolves a picked ``.mp3`` file relative to its album folder,
  refusing any path outside the album or equal to the album folder itself.
- ``use_track_cover_argv``: builds ``art --mode apply --album <item> --cover
  track:<rel_path> --progress-lines``.
- ``undo_track_tags_argv``: verifies containment inside ``<item>`` and builds
  ``album --mode undo --album <item> --pending --track <file> --progress-lines``.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Final, TextIO

import td_compound
import td_rules_codec  # noqa: F401 - bootstraps album/src, art/src, and album_kit/src
import ak_summary
import ts_undo_state


#: Global sweep modes mapped to ``(subcommand, mode, extra_args, supports_refresh)``.
SWEEP_MODES: Final[Mapping[str, tuple[str, str, tuple[str, ...], bool]]] = {
    "sweep": ("sweep", "apply", (), True),
    "art-sweep": ("art-sweep", "apply", (), True),
    "art-sweep-find": ("art-sweep", "find", (), False),
    "scan-library-tags": ("sweep", "scan", (), False),
    "scan-library-art": ("art-sweep", "scan", (), False),
    "restart-sweep": ("sweep", "apply", ("--restart",), True),
    "restart-art-sweep": ("art-sweep", "apply", ("--restart",), True),
}


def sweep_argv(
    mode: str,
    library: Path,
    *,
    python: str = sys.executable,
    script: Path,
) -> tuple[list[str], bool]:
    """Build ``tagsmith.py`` sweep argv and return ``(argv, supports_refresh)``."""
    subcommand, sub_mode, extra, supports_refresh = SWEEP_MODES[mode]
    return (
        [
            python,
            str(script),
            subcommand,
            "--mode",
            sub_mode,
            *extra,
            "--library",
            str(library),
        ],
        supports_refresh,
    )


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


def run_scan_album(
    item: Path,
    *,
    script: Path,
    python: str = sys.executable,
    capture_runner: td_compound.CaptureRunner | None = None,
    undo_suffix_fn: td_compound.UndoSuffixFn = _undo_suffix,
    out: TextIO | None = None,
) -> int:
    """Run read-only tag and art scans on *item* and print a single Dock summary line."""
    runner = td_compound.capture_argv if capture_runner is None else capture_runner
    exit_code = 0

    tags_code, tags_out = runner(
        [python, str(script), "album", "--mode", "scan", "--album", str(item), "--json"]
    )
    tags_payload = _parse_json_dict(tags_out)
    dirty_tracks = _int_field(tags_payload, "dirty_tracks") if tags_payload else 0
    if tags_code != 0:
        exit_code = tags_code
    elif tags_payload is None:
        print("scan-album (tags): invalid JSON output", file=sys.stderr)
        exit_code = 1

    art_code, art_out = runner(
        [python, str(script), "art", "--mode", "scan", "--album", str(item), "--json"]
    )
    art_payload = _parse_json_dict(art_out)
    raw_findings = art_payload.get("findings") if art_payload else None
    art_findings = len(raw_findings) if isinstance(raw_findings, list) else 0
    if art_code != 0:
        if exit_code == 0:
            exit_code = art_code
    elif art_payload is None:
        print("scan-album (art): invalid JSON output", file=sys.stderr)
        if exit_code == 0:
            exit_code = 1

    suffix = undo_suffix_fn(item)
    _emit_line(
        ak_summary.counts_line(
            ("tags dirty", dirty_tracks),
            ("art findings", art_findings),
            *suffix,
        ),
        out,
    )
    return exit_code


def relative_track_path(item: Path, file: Path) -> str:
    """Resolve *file* as a POSIX path inside *item*, or raise ``ValueError``."""
    try:
        resolved_item = item.resolve()
        resolved_file = file.resolve()
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"cannot resolve track {file} in album {item}: {exc}") from exc
    try:
        rel = resolved_file.relative_to(resolved_item)
    except ValueError as exc:
        raise ValueError(f"track {file} is outside album {item}") from exc
    if not rel.parts:
        raise ValueError(f"track {file} must be a file inside album {item}")
    return rel.as_posix()


def use_track_cover_argv(
    item: Path,
    file: Path,
    *,
    python: str = sys.executable,
    script: Path,
) -> list[str]:
    """Build ``art --mode apply --cover track:<rel_path>`` argv for *file* in *item*."""
    rel = relative_track_path(item, file)
    return [
        python,
        str(script),
        "art",
        "--mode",
        "apply",
        "--album",
        str(item),
        "--cover",
        f"track:{rel}",
        "--progress-lines",
    ]


def undo_track_tags_argv(
    item: Path,
    file: Path,
    *,
    python: str = sys.executable,
    script: Path,
) -> list[str]:
    """Build ``album --mode undo --pending --track <file>`` argv after containment check."""
    relative_track_path(item, file)
    resolved_item = item.resolve()
    resolved_file = file.resolve()
    return [
        python,
        str(script),
        "album",
        "--mode",
        "undo",
        "--album",
        str(resolved_item),
        "--pending",
        "--track",
        str(resolved_file),
        "--progress-lines",
    ]
