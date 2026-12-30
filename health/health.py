#!/usr/bin/env python3
"""tagsmith health: library-wide and single-album MP3 health checks, fixes, and undo.

Covers four checks:
1. ``integrity`` (scan only): corrupt/truncated MP3 detection and fake-320 spectral check.
2. ``gain`` (scan, apply, undo): MP3Gain album loudness check, clip-guarded apply, and undo.
3. ``duplicates`` (scan on ``--library`` only): candidate grouping and audio confirmation.
4. ``genres`` (scan, apply, undo): ``TCON`` vocabulary scan, explicit map rewrite, and
   lossless byte-for-byte undo.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

#: Private modules folder beside this entry point.
SRC_DIR: Final = Path(__file__).resolve().parent / "src"
sys.path.insert(0, str(SRC_DIR))

import th_located  # noqa: E402, F401 - puts album/src and shared libraries on sys.path
import ts_inflate  # noqa: E402 - import follows th_located bootstrap

ts_inflate.install()

import ak_album  # noqa: E402 - import follows th_located bootstrap
import ak_exit  # noqa: E402 - import follows th_located bootstrap
import ak_run_folders  # noqa: E402 - import follows th_located bootstrap
import ak_sweep_base  # noqa: E402 - import follows th_located bootstrap
import library_walk  # noqa: E402 - import follows th_located bootstrap
import stdio_utf8  # noqa: E402 - import follows th_located bootstrap
import th_action  # noqa: E402 - import follows th_located bootstrap
import th_duplicates  # noqa: E402 - import follows th_located bootstrap
import th_gain  # noqa: E402 - import follows th_located bootstrap
import th_genres  # noqa: E402 - import follows th_located bootstrap
import th_integrity  # noqa: E402 - import follows th_located bootstrap
import th_report  # noqa: E402 - import follows th_located bootstrap
import ts_rules  # noqa: E402 - import follows th_located bootstrap
import ts_undo_state  # noqa: E402 - import follows th_located bootstrap
from ak_exit import (  # noqa: E402 - re-export
    EXIT_CANNOT_RUN as EXIT_CANNOT_RUN,
    EXIT_INTERRUPTED as EXIT_INTERRUPTED,
    EXIT_OK as EXIT_OK,
    EXIT_TRACK_ERRORS as EXIT_TRACK_ERRORS,
)
from ts_errors import TagsmithError  # noqa: E402 - import follows th_located bootstrap
from ts_layout import TAGSMITH_LAYOUT  # noqa: E402 - import follows th_located bootstrap

#: Mode names accepted by ``--mode``.
MODE_SCAN: Final = "scan"
MODE_APPLY: Final = "apply"
MODE_UNDO: Final = "undo"
ALL_MODES: Final = (MODE_SCAN, MODE_APPLY, MODE_UNDO)

#: Check names accepted by ``--check``.
CHECK_INTEGRITY: Final = "integrity"
CHECK_GAIN: Final = "gain"
CHECK_DUPLICATES: Final = "duplicates"
CHECK_GENRES: Final = "genres"
ALL_CHECKS: Final = (CHECK_INTEGRITY, CHECK_GAIN, CHECK_DUPLICATES, CHECK_GENRES)
WRITABLE_CHECKS: Final = (CHECK_GAIN, CHECK_GENRES)

#: Help epilog stating prerequisites and typical workflow.
EPILOG: Final = """\
Prerequisites:
  - Python >= 3.12 with mutagen and numpy installed (see pyproject.toml).
  - ffmpeg on PATH for --check integrity (and for --check duplicates without fpcalc).
  - mp3gain on PATH for --mode apply / --mode undo with --check gain.
  - Optional [health] and [genres] tables in rules.toml.

Typical workflow:
  1. --library <dir> --mode scan                 Run all 4 health checks read-only.
  2. --album <dir> --mode apply --check gain     Apply clip-guarded 99 dB MP3Gain.
  3. --album <dir> --mode apply --check genres   Apply explicit [genres.map] rewrites.
  4. --album <dir> --mode undo                   Restore the latest health gain/genres run.
"""

#: External command runner seam matching `th_integrity`, `th_duplicates`, and `th_gain`.
RunCommandFn = Callable[[Sequence[str], float], tuple[int, bytes, bytes]]


@dataclass(frozen=True)
class Wiring:
    """External seams injected into `health.main` for testing."""

    which: Callable[[str], str | None]
    run_command: RunCommandFn
    acquire_lock: ak_album.AcquireLock
    environ: Mapping[str, str]


class _HelpFormatter(
    argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter
):
    """Show auto-derived defaults for non-None optional flags, preserving epilog layout."""

    def _get_help_string(self, action: argparse.Action) -> str | None:
        """Omit misleading ``(default: None)`` on required or unset optional flags."""
        if action.required or action.default is None:
            return action.help
        return super()._get_help_string(action)


def real_wiring() -> Wiring:
    """Return production `Wiring`: live PATH lookup, bounded runner, lock, and env."""
    return Wiring(
        which=shutil.which,
        run_command=th_gain.default_run_mp3gain,
        acquire_lock=ak_album.acquire_album_lock,
        environ=os.environ,
    )


def build_parser(prog: str | None = None) -> argparse.ArgumentParser:
    """Build the named-option CLI parser for `tagsmith health`."""
    parser = argparse.ArgumentParser(
        prog=prog,
        description=(
            "Run MP3 library or single-album health checks (integrity, gain, "
            "duplicates, genres), apply reversible gain and genre fixes, or undo them."
        ),
        formatter_class=_HelpFormatter,
        epilog=EPILOG,
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--library",
        type=ak_sweep_base.absolute_path,
        default=None,
        help="Root directory of the music library (<library>/<Artist>/<Album>).",
    )
    target.add_argument(
        "--album",
        type=ak_sweep_base.absolute_path,
        default=None,
        help="Single album directory containing MP3 files.",
    )
    parser.add_argument(
        "--mode",
        choices=ALL_MODES,
        default=MODE_SCAN,
        help="scan: read-only report. apply: write gain/genre fixes. undo: revert fixes.",
    )
    parser.add_argument(
        "--check",
        action="append",
        default=None,
        help=(
            "Repeatable or comma-separated checks from integrity, gain, duplicates, "
            "genres. Defaults to all applicable checks for the target and mode."
        ),
    )
    parser.add_argument(
        "--rules",
        type=Path,
        default=None,
        help=(
            "Path to rules.toml; defaults to $XDG_CONFIG_HOME/tagsmith/rules.toml "
            "or built-in defaults."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=None,
        help="apply only: preview gain and genre changes without modifying disk.",
    )
    parser.add_argument(
        "--changed-list",
        type=Path,
        default=None,
        help=(
            "apply and undo only: write absolute paths of modified MP3s (one per line); "
            "refused with --dry-run."
        ),
    )
    parser.add_argument(
        "--progress-lines",
        action="store_true",
        default=None,
        help=(
            "Emit per-album progress and append album undo state to the final counts "
            "line on --album runs; refused with --json."
        ),
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=None,
        help="Emit the mode report as structured JSON on stdout; refused with --progress-lines.",
    )
    return parser


def resolve_checks(
    parser: argparse.ArgumentParser,
    args: argparse.Namespace,
) -> tuple[str, ...]:
    """Validate flag combinations and return the ordered tuple of active check names."""
    if args.dry_run and args.mode != MODE_APPLY:
        parser.error("--dry-run is only valid with --mode apply")
    if args.changed_list is not None:
        if args.mode not in (MODE_APPLY, MODE_UNDO):
            parser.error("--changed-list is only valid with --mode apply or undo")
        if args.dry_run:
            parser.error("--changed-list cannot be used with --dry-run")
    if args.progress_lines and args.json:
        parser.error("--progress-lines cannot be used with --json")

    if not args.check:
        if args.mode == MODE_SCAN:
            album_checks = (CHECK_INTEGRITY, CHECK_GAIN, CHECK_GENRES)
            return ALL_CHECKS if args.library is not None else album_checks
        return WRITABLE_CHECKS

    chosen: list[str] = []
    for raw in args.check:
        for token in raw.split(","):
            name = token.strip().lower()
            if not name:
                continue
            if name not in ALL_CHECKS:
                parser.error(
                    f"unknown --check {name!r}; choose from {', '.join(ALL_CHECKS)}"
                )
            if name not in chosen:
                chosen.append(name)
    if not chosen:
        parser.error("--check requires at least one check name")

    if args.album is not None and CHECK_DUPLICATES in chosen:
        parser.error("--check duplicates is only valid with --library")
    if args.mode in (MODE_APPLY, MODE_UNDO):
        disallowed = [name for name in chosen if name not in WRITABLE_CHECKS]
        if disallowed:
            parser.error(
                f"--check {', '.join(disallowed)} is report-only and cannot run with "
                f"--mode {args.mode}"
            )
    return tuple(chosen)


def _notice(text: str) -> None:
    """Write one diagnostic or progress line to stderr with unsafe chars escaped."""
    print(stdio_utf8.spell_unsafe(text), file=sys.stderr)


def _write_stdout(text: str) -> None:
    """Write *text* directly to stdout and flush."""
    sys.stdout.write(text)
    sys.stdout.flush()


def _discover_albums(args: argparse.Namespace) -> tuple[Path, list[Path], list[str]]:
    """Return `(target, album_dirs, skip_errors)` for `--album` or `--library`."""
    if args.album is not None:
        album = ak_album.resolve_album(args.album)
        return album, [album], []
    library = ak_album.resolve_album(args.library)
    skipped: list[str] = []
    albums = library_walk.album_dirs(
        library, on_skip=lambda name: skipped.append(f"unreadable folder: {name}")
    )
    return library, albums, skipped


def _collect_album_tracks(
    albums: Sequence[Path],
) -> tuple[list[tuple[Path, tuple[Path, ...]]], list[str]]:
    """Walk each album in *albums* and return `([(album, tracks), ...], errors)`."""
    collected: list[tuple[Path, tuple[Path, ...]]] = []
    errors: list[str] = []
    for album in albums:
        try:
            found = ak_album.walk_album(album, TAGSMITH_LAYOUT)
        except OSError as exc:
            errors.append(f"{album}: {exc}")
            continue
        collected.append((album, found.tracks))
    return collected, errors


def _undo_suffix(
    args: argparse.Namespace, target: Path, prog: str
) -> th_report.UndoSuffix | None:
    """Return album undo state suffix when `--album --progress-lines` is active."""
    if args.album is not None and args.progress_lines:
        return ts_undo_state.undo_state_suffix(target, prog=prog, notice=_notice)
    return None


def _run_scan(
    args: argparse.Namespace,
    checks: tuple[str, ...],
    wiring: Wiring,
    prog: str,
) -> int:
    """Execute `--mode scan` across the requested checks."""
    rules = ts_rules.load_rules(args.rules, wiring.environ)
    target, albums, errors = _discover_albums(args)
    album_tracks, walk_errors = _collect_album_tracks(albums)
    errors.extend(walk_errors)

    all_tracks = [track for _alb, tracks in album_tracks for track in tracks]
    integrity_results: tuple[th_integrity.TrackIntegrity, ...] = ()
    gain_results: tuple[th_gain.AlbumGainScan, ...] = ()
    dup_report: th_duplicates.DuplicateReport | None = None
    genre_report: th_genres.GenreScanReport | None = None

    if CHECK_INTEGRITY in checks:
        integrity_results = th_integrity.check_tracks_integrity(
            all_tracks,
            min_kbps=rules.health.fake_320_min_kbps,
            cutoff_hz=rules.health.fake_320_cutoff_hz,
            which=wiring.which,
            run_ffmpeg=wiring.run_command,
        )
    if CHECK_GAIN in checks:
        gain_results = tuple(
            th_gain.scan_album_gain(
                album, tracks, target_db=rules.health.gain_target_db
            )
            for album, tracks in album_tracks
        )
    if CHECK_DUPLICATES in checks:
        dup_pairs = [(alb, track) for alb, tracks in album_tracks for track in tracks]
        dup_report = th_duplicates.detect_duplicates(
            dup_pairs, which=wiring.which, run_command=wiring.run_command
        )
    if CHECK_GENRES in checks:
        genre_report = th_genres.scan_genres(album_tracks, rules.genres)

    summary = th_report.ScanSummary(
        target=target,
        checks=checks,
        album_count=len(album_tracks),
        integrity=integrity_results,
        gain=gain_results,
        duplicates=dup_report,
        genres=genre_report,
        errors=tuple(errors),
    )
    suffix = _undo_suffix(args, target, prog)
    with ak_exit.report_writes():
        _write_stdout(
            th_report.format_scan_json(summary)
            if args.json
            else th_report.format_scan_text(summary, undo_suffix=suffix)
        )
    return EXIT_TRACK_ERRORS if summary.has_errors else EXIT_OK


def _run_action(
    args: argparse.Namespace,
    checks: tuple[str, ...],
    wiring: Wiring,
    prog: str,
) -> int:
    """Execute `--mode apply` or `--mode undo` for `gain` and/or `genres`."""
    rules = ts_rules.load_rules(args.rules, wiring.environ)
    target, albums, errors = _discover_albums(args)
    album_tracks, walk_errors = _collect_album_tracks(albums)
    errors.extend(walk_errors)

    summary = th_action.execute_actions(
        mode=args.mode,
        target=target,
        is_library=args.library is not None,
        checks=checks,
        dry_run=bool(args.dry_run),
        progress_lines=bool(args.progress_lines),
        changed_list=args.changed_list,
        album_tracks=album_tracks,
        initial_errors=errors,
        rules=rules,
        which=wiring.which,
        run_command=wiring.run_command,
        acquire_lock=wiring.acquire_lock,
        notice=_notice,
    )
    suffix = _undo_suffix(args, target, prog)
    with ak_exit.report_writes():
        _write_stdout(
            th_report.format_action_json(summary)
            if args.json
            else th_report.format_action_text(summary, undo_suffix=suffix)
        )
    if summary.changed_list_error is not None:
        return ak_exit.EXIT_RECORD_NOT_WRITTEN
    return EXIT_TRACK_ERRORS if summary.error_count else EXIT_OK


def main(
    argv: Sequence[str] | None = None,
    *,
    wiring: Wiring | None = None,
    prog: str | None = None,
) -> int:
    """Parse CLI options, run the selected health mode, and return its exit code."""
    stdio_utf8.force_utf8_streams(sys.stdout, sys.stderr)
    parser = build_parser(prog or os.path.basename(sys.argv[0]) or None)
    args = parser.parse_args(argv)
    checks = resolve_checks(parser, args)
    active_wiring = wiring or real_wiring()
    try:
        if args.mode == MODE_SCAN:
            return _run_scan(args, checks, active_wiring, parser.prog)
        return _run_action(args, checks, active_wiring, parser.prog)
    except (
        th_integrity.MissingToolError,
        th_duplicates.MissingToolError,
        th_gain.MissingToolError,
        ak_album.LockHeldError,
        ak_album.AlbumUnusableError,
        ak_run_folders.RunFolderLinkError,
        TagsmithError,
        OSError,
    ) as error:
        ak_exit.last_notice(f"{parser.prog}: {error}", _notice)
        return EXIT_CANNOT_RUN
    except ak_exit.ReportNotWrittenError as error:
        return ak_exit.lost_report_exit(error, parser.prog, _notice)
    except KeyboardInterrupt:
        _notice(f"{parser.prog}: interrupted")
        return EXIT_INTERRUPTED


if __name__ == "__main__":  # pragma: no cover - CLI entry point; main() is tested
    sys.exit(main())
