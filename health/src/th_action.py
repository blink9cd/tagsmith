"""Apply and undo execution loop for `tagsmith health`.

Runs per-album `gain` and `genres` apply/undo actions, pre-flights `mp3gain` once before
bulk `--library` runs, isolates per-album errors on `--library` sweeps so remaining albums
still complete, deduplicates modified track paths, and writes `--changed-list`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Final

import th_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ak_album  # noqa: E402 - import follows th_located bootstrap
import ak_changed  # noqa: E402 - import follows th_located bootstrap
import ak_run_folders  # noqa: E402 - import follows th_located bootstrap
import th_gain  # noqa: E402 - import follows th_located bootstrap
import th_genres  # noqa: E402 - import follows th_located bootstrap
import th_report  # noqa: E402 - import follows th_located bootstrap
import ts_rules  # noqa: E402 - import follows th_located bootstrap

#: Per-album errors caught and recorded during bulk `--library` apply/undo sweeps.
_BULK_ALBUM_ERRORS: Final = (
    ak_album.LockHeldError,
    ak_album.AlbumUnusableError,
    ak_run_folders.RunFolderLinkError,
    OSError,
)


def _run_album_gain(
    mode: str,
    album: Path,
    tracks: tuple[Path, ...],
    rules: ts_rules.Rules,
    dry_run: bool,
    which: Callable[[str], str | None],
    run_command: Callable[[Sequence[str], float], tuple[int, bytes, bytes]],
    acquire_lock: ak_album.AcquireLock,
) -> th_gain.AlbumGainAction:
    """Dispatch `apply_album_gain` or `undo_album_gain` for one album."""
    if mode == "apply":
        return th_gain.apply_album_gain(
            album,
            tracks,
            target_db=rules.health.gain_target_db,
            dry_run=dry_run,
            which=which,
            run_mp3gain=run_command,
            acquire_lock=acquire_lock,
        )
    return th_gain.undo_album_gain(
        album,
        which=which,
        run_mp3gain=run_command,
        acquire_lock=acquire_lock,
    )


def _run_album_genres(
    mode: str,
    album: Path,
    tracks: tuple[Path, ...],
    rules: ts_rules.Rules,
    dry_run: bool,
    acquire_lock: ak_album.AcquireLock,
) -> th_genres.AlbumGenreAction:
    """Dispatch `apply_album_genres` or `undo_album_genres` for one album."""
    if mode == "apply":
        return th_genres.apply_album_genres(
            album,
            tracks,
            rules.genres,
            dry_run=dry_run,
            acquire_lock=acquire_lock,
        )
    return th_genres.undo_album_genres(album, acquire_lock=acquire_lock)


def execute_actions(
    *,
    mode: str,
    target: Path,
    is_library: bool,
    checks: tuple[str, ...],
    dry_run: bool,
    progress_lines: bool,
    changed_list: Path | None,
    album_tracks: Sequence[tuple[Path, tuple[Path, ...]]],
    initial_errors: Sequence[str],
    rules: ts_rules.Rules,
    which: Callable[[str], str | None],
    run_command: Callable[[Sequence[str], float], tuple[int, bytes, bytes]],
    acquire_lock: ak_album.AcquireLock,
    notice: Callable[[str], None],
) -> th_report.ActionSummary:
    """Run apply/undo across *album_tracks* and return the aggregated `ActionSummary`."""
    if is_library and "gain" in checks and not dry_run:
        if which("mp3gain") is None:
            raise th_gain.MissingToolError("mp3gain not found on PATH")

    errors = list(initial_errors)
    gain_actions: list[th_gain.AlbumGainAction] = []
    genre_actions: list[th_genres.AlbumGenreAction] = []
    changed_paths: list[Path] = []
    unchanged_paths: set[Path] = set()
    errored_paths: set[Path] = set()
    error_count = len(errors)

    # Apply runs gain then genres; undo reverses that order (genres then gain) so
    # genre raw-tag restores verify audio_sha256 before mp3gain modifies audio frames.
    check_order = ("genres", "gain") if mode == "undo" else ("gain", "genres")
    for idx, (album, tracks) in enumerate(album_tracks, start=1):
        if progress_lines:
            notice(f"[{idx}/{len(album_tracks)}] {album.name}")
        for check in check_order:
            if check not in checks:
                continue
            if check == "gain":
                try:
                    g_act = _run_album_gain(
                        mode,
                        album,
                        tracks,
                        rules,
                        dry_run,
                        which,
                        run_command,
                        acquire_lock,
                    )
                except _BULK_ALBUM_ERRORS as exc:
                    if not is_library:
                        raise
                    errors.append(f"{album}: {exc}")
                    errored_paths.update(p.resolve() for p in tracks)
                    error_count += 1
                else:
                    gain_actions.append(g_act)
                    if g_act.status in ("changed", "would_change", "undone"):
                        changed_paths.extend(g_act.track_paths)
                    elif g_act.status == "unchanged":
                        unchanged_paths.update(p.resolve() for p in tracks)
                    else:
                        errored_paths.update(p.resolve() for p in tracks)
                        error_count += 1
            else:
                try:
                    t_act = _run_album_genres(
                        mode, album, tracks, rules, dry_run, acquire_lock
                    )
                except _BULK_ALBUM_ERRORS as exc:
                    if not is_library:
                        raise
                    errors.append(f"{album}: {exc}")
                    errored_paths.update(p.resolve() for p in tracks)
                    error_count += 1
                else:
                    genre_actions.append(t_act)
                    changed_paths.extend(t_act.changed_tracks)
                    t_errors: set[Path] = set()
                    for rel, _ in t_act.errors:
                        if rel in ("", "."):
                            t_errors.update(p.resolve() for p in tracks)
                        else:
                            t_errors.add((album / rel).resolve())
                    errored_paths.update(t_errors)
                    if t_act.unchanged_count > 0:
                        t_changed = {p.resolve() for p in t_act.changed_tracks}
                        candidates = [
                            p.resolve()
                            for p in tracks
                            if p.resolve() not in t_changed
                            and p.resolve() not in t_errors
                        ]
                        unchanged_paths.update(candidates[: t_act.unchanged_count])
                    error_count += len(t_act.errors)

    unique_changed = tuple(dict.fromkeys(p.resolve() for p in changed_paths))
    unchanged_count = len(unchanged_paths - set(unique_changed) - errored_paths)
    changed_list_error: str | None = None
    if changed_list is not None:
        list_err = ak_changed.save_changed_list(
            changed_list, [str(p) for p in unique_changed], notice
        )
        if list_err is not None:
            changed_list_error = list_err
            errors.append(list_err)
            error_count += 1

    return th_report.ActionSummary(
        mode=mode,
        target=target,
        checks=checks,
        dry_run=dry_run,
        changed_count=len(unique_changed),
        unchanged_count=unchanged_count,
        error_count=error_count,
        changed_paths=unique_changed,
        gain_actions=tuple(gain_actions),
        genre_actions=tuple(genre_actions),
        errors=tuple(errors),
        changed_list_error=changed_list_error,
    )


#: Type alias re-exported for callers checking environment mappings.
EnvMap = Mapping[str, str]
