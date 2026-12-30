"""MP3Gain album loudness scan, lossless clip-guarded apply, and undo.

Reads APEv2 tags to detect unprocessed or wrong-target albums while treating
clip-limited albums as clean, running under `.tagsmith/lock` with atomic undo markers
at ``<album>/.tagsmith-health/gain/pending.json``.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import subprocess
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from mutagen import MutagenError
from mutagen.apev2 import APENoHeaderError, APEv2

import th_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ak_album  # noqa: E402 - import follows th_located bootstrap
import ak_files  # noqa: E402 - import follows th_located bootstrap
import ak_run_folders  # noqa: E402 - import follows th_located bootstrap
import bounded_run  # noqa: E402 - import follows th_located bootstrap
import th_genres_io  # noqa: E402 - import follows th_located bootstrap
import ts_undo_state  # noqa: E402 - import follows th_located bootstrap
from ts_layout import TAGSMITH_LAYOUT  # noqa: E402 - import follows th_located bootstrap

#: Scan status for an album's MP3Gain state.
GainStatus = Literal["ok", "unprocessed", "wrong_target", "clip_limited", "error"]
#: Action status for gain apply or undo on one album.
GainActionStatus = Literal["changed", "would_change", "unchanged", "undone", "error"]
#: Callable seam for executing `mp3gain` with an explicit timeout.
RunMp3GainFn = Callable[[Sequence[str], float], tuple[int, bytes, bytes]]
#: Callable seam for locating an executable on PATH.
WhichFn = Callable[[str], str | None]

#: Default MP3Gain target loudness (dB).
DEFAULT_TARGET_DB: Final[float] = 99.0
#: ReplayGain reference loudness used by `mp3gain` (dB).
MP3GAIN_BASE_DB: Final[float] = 89.0
#: MP3Gain step size tolerance (dB).
STEP_TOLERANCE_DB: Final[float] = 1.5
#: Exact linear peak multiplier for one MP3Gain step (`2^(1/4)` ≈ 1.50515 dB).
_STEP_PEAK_FACTOR: Final[float] = 2.0**0.25
#: Default per-album `mp3gain` subprocess timeout (seconds).
DEFAULT_TIMEOUT_S: Final[float] = 300.0
#: Hidden directory under an album holding health undo metadata.
HEALTH_DIR_NAME: Final[str] = ".tagsmith-health"
#: Subdirectory for gain undo markers.
GAIN_SUBDIR_NAME: Final[str] = "gain"
#: Pending undo marker filename.
PENDING_FILE_NAME: Final[str] = "pending.json"


class MissingToolError(RuntimeError):
    """Raised when `mp3gain` is not available on PATH."""


@dataclass(frozen=True)
class AlbumGainScan:
    """MP3Gain scan outcome for one album."""

    album: Path
    status: GainStatus
    track_count: int
    implied_db: float | None = None
    album_peak: float | None = None
    detail: str | None = None


@dataclass(frozen=True)
class AlbumGainAction:
    """Outcome of applying or undoing MP3Gain on one album."""

    album: Path
    status: GainActionStatus
    track_paths: tuple[Path, ...] = ()
    detail: str | None = None


def default_run_mp3gain(
    args: Sequence[str],
    timeout_s: float,
) -> tuple[int, bytes, bytes]:
    """Execute *args* with an explicit *timeout_s* and return `(code, stdout, stderr)`."""
    completed = bounded_run.run_bounded_bytes(list(args), timeout=timeout_s)
    return completed.returncode, completed.stdout, completed.stderr


def _parse_db_value(raw: str) -> float | None:
    """Parse a finite ReplayGain dB string such as ``'-9.50 dB'`` into a float, or `None`."""
    cleaned = raw.strip()
    if cleaned.lower().endswith("db"):
        cleaned = cleaned[:-2].strip()
    return _parse_peak_value(cleaned)


def _parse_peak_value(raw: str | None) -> float | None:
    """Parse a finite ReplayGain peak string into a float, or `None` when absent/invalid."""
    if raw is None:
        return None
    try:
        value = float(raw.strip())
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _read_mp3gain_undo(track: Path) -> str | None:
    """Return the stripped `MP3GAIN_UNDO` APEv2 value on *track*, or `None` if absent."""
    try:
        tags = APEv2(track)
    except (APENoHeaderError, MutagenError, OSError):
        return None
    for key, val in tags.items():
        if str(key).upper() == "MP3GAIN_UNDO":
            cleaned = str(val).strip()
            return cleaned or None
    return None


def _parse_undo_steps(raw: str | None) -> int | None:
    """Parse symmetric `MP3GAIN_UNDO` ``'+002,+002,N'`` into integer steps, or `None`."""
    if raw is None:
        return None
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) < 2:
        return None
    try:
        left, right = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    return left if left == right else None


def _first_diagnostic(stderr: bytes) -> str:
    """Return the first non-empty line decoded from *stderr*, or an empty string."""
    for raw_line in stderr.decode("utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if line:
            return line
    return ""


def _read_track_gain(
    track: Path,
) -> tuple[GainStatus, float | None, float | None, str | None]:
    """Inspect APEv2 gain tags on one *track* and return `(status, implied_db, peak, detail)`."""
    try:
        tags = APEv2(track)
    except APENoHeaderError:
        return "unprocessed", None, None, f"missing APEv2 tags on {track.name}"
    except (MutagenError, OSError) as exc:
        return "error", None, None, f"{track.name}: {exc}"

    by_upper = {str(key).upper(): str(val) for key, val in tags.items()}
    undo_val = by_upper.get("MP3GAIN_UNDO", "").strip()
    gain_raw = by_upper.get("REPLAYGAIN_ALBUM_GAIN", "").strip()
    if not undo_val or not gain_raw:
        return "unprocessed", None, None, f"missing MP3Gain tags on {track.name}"

    album_gain_db = _parse_db_value(gain_raw)
    if album_gain_db is None:
        return (
            "unprocessed",
            None,
            None,
            f"unparseable REPLAYGAIN_ALBUM_GAIN on {track.name}: {gain_raw!r}",
        )
    implied_db = MP3GAIN_BASE_DB - album_gain_db
    peak = _parse_peak_value(by_upper.get("REPLAYGAIN_ALBUM_PEAK"))
    return "ok", implied_db, peak, None


def scan_album_gain(
    album: Path,
    tracks: Sequence[Path],
    *,
    target_db: float = DEFAULT_TARGET_DB,
) -> AlbumGainScan:
    """Scan APEv2 tags across *tracks* of *album* against *target_db*."""
    if not tracks:
        return AlbumGainScan(album=album, status="ok", track_count=0)

    saw_clip_limited = False
    rep_implied: float | None = None
    rep_peak: float | None = None

    for track in tracks:
        read_status, implied_db, peak, detail = _read_track_gain(track)
        if read_status in ("error", "unprocessed"):
            return AlbumGainScan(
                album=album,
                status=read_status,
                track_count=len(tracks),
                detail=detail,
            )
        assert implied_db is not None  # guaranteed when read_status == "ok"
        if rep_implied is None:
            rep_implied = implied_db
            rep_peak = peak
        if abs(implied_db - target_db) <= STEP_TOLERANCE_DB:
            continue
        if (
            implied_db < target_db
            and peak is not None
            and peak * _STEP_PEAK_FACTOR > 1.0
        ):
            saw_clip_limited = True
            continue
        return AlbumGainScan(
            album=album,
            status="wrong_target",
            track_count=len(tracks),
            implied_db=implied_db,
            album_peak=peak,
            detail=f"implied {implied_db:.1f} dB vs target {target_db:.1f} dB",
        )

    final_status: GainStatus = "clip_limited" if saw_clip_limited else "ok"
    return AlbumGainScan(
        album=album,
        status=final_status,
        track_count=len(tracks),
        implied_db=rep_implied,
        album_peak=rep_peak,
    )


def _pending_marker_path(album: Path) -> Path:
    """Return `<album>/.tagsmith-health/gain/pending.json`, refusing symlinks along the way."""
    health_dir = album / HEALTH_DIR_NAME
    gain_dir = health_dir / GAIN_SUBDIR_NAME
    marker = gain_dir / PENDING_FILE_NAME
    for candidate in (health_dir, gain_dir, marker):
        if ak_run_folders.is_link_or_junction(candidate):
            raise ak_run_folders.RunFolderLinkError(
                f"refusing symlinked health state path: {candidate}"
            )
    return marker


def _file_sha256(path: Path) -> str | None:
    """Return the hex SHA-256 of *path*, or `None` if unreadable."""
    try:
        with path.open("rb") as handle:
            return hashlib.file_digest(handle, "sha256").hexdigest()
    except OSError:
        return None


def _pending_peer_error(album: Path) -> str | None:
    """Return a refusal detail when un-accepted tag/art/identify/genre runs exist."""
    halves: list[str] = list(ts_undo_state.pending_halves(album))
    genres_dir = th_genres_io.genres_root(album)
    if genres_dir.is_dir():
        try:
            if (
                th_genres_io.newest_pending_run(genres_dir) is not None
                and "genres" not in halves
            ):
                halves.append("genres")
        except (OSError, ValueError) as exc:
            return f"cannot verify pending genres runs: {exc}"
    if not halves:
        return None
    names = ", ".join(halves)
    return (
        f"pending {names} run(s) exist; accept or undo them before modifying "
        "audio gain so audio_sha256 undo integrity is preserved"
    )


def _run_mp3gain_cmd(
    args: Sequence[str],
    timeout_s: float,
    runner: RunMp3GainFn,
) -> str | None:
    """Invoke *runner* on *args*; return an error string on failure or `None` on success."""
    try:
        code, _stdout, stderr = runner(args, timeout_s)
    except subprocess.TimeoutExpired:
        return f"mp3gain timed out after {timeout_s:g}s"
    except OSError as exc:
        return str(exc)
    if code != 0:
        diag = _first_diagnostic(stderr)
        return diag or f"mp3gain exited with code {code}"
    return None


def apply_album_gain(
    album: Path,
    tracks: Sequence[Path],
    *,
    target_db: float = DEFAULT_TARGET_DB,
    dry_run: bool = False,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    which: WhichFn = shutil.which,
    run_mp3gain: RunMp3GainFn | None = None,
    acquire_lock: ak_album.AcquireLock = ak_album.acquire_album_lock,
) -> AlbumGainAction:
    """Apply lossless clip-guarded `mp3gain` to *album* if unprocessed or wrong target."""
    delta = target_db - MP3GAIN_BASE_DB
    if dry_run:
        scan = scan_album_gain(album, tracks, target_db=target_db)
        if scan.status == "error":
            return AlbumGainAction(album=album, status="error", detail=scan.detail)
        if scan.status in ("ok", "clip_limited"):
            return AlbumGainAction(album=album, status="unchanged")
        return AlbumGainAction(
            album=album,
            status="would_change",
            track_paths=tuple(tracks),
            detail=f"would run mp3gain -a -k -d {delta:g}",
        )

    runner = run_mp3gain if run_mp3gain is not None else default_run_mp3gain
    with ak_album.album_lock(album, TAGSMITH_LAYOUT, acquire=acquire_lock):
        scan = scan_album_gain(album, tracks, target_db=target_db)
        if scan.status == "error":
            return AlbumGainAction(album=album, status="error", detail=scan.detail)
        if scan.status in ("ok", "clip_limited"):
            return AlbumGainAction(album=album, status="unchanged")
        peer_err = _pending_peer_error(album)
        if peer_err is not None:
            return AlbumGainAction(album=album, status="error", detail=peer_err)
        marker = _pending_marker_path(album)
        existing = _load_pending(album, marker)
        if existing is not None:
            detail = (
                existing
                if isinstance(existing, str)
                else "pending gain run exists; undo it before applying gain again"
            )
            return AlbumGainAction(album=album, status="error", detail=detail)

        mp3gain_bin = which("mp3gain")
        if mp3gain_bin is None:
            raise MissingToolError("mp3gain not found on PATH")

        marker.parent.mkdir(parents=True, exist_ok=True)
        rel_tracks = [track.relative_to(album).as_posix() for track in tracks]
        pre_hashes = {track: _file_sha256(track) for track in tracks}
        payload = {
            "pending": True,
            "target_db": target_db,
            "tracks": rel_tracks,
            "prior_undo": {
                rel: _read_mp3gain_undo(track)
                for rel, track in zip(rel_tracks, tracks, strict=True)
            },
        }
        encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
        # Persist the undo marker before mutating audio so partial/crashed runs stay undoable.
        ak_files.write_confirmed(marker, encoded)

        args = [mp3gain_bin, "-a", "-k", "-d", f"{delta:g}", *(str(t) for t in tracks)]
        err = _run_mp3gain_cmd(args, timeout_s, runner)
        if err is not None:
            if all(pre_hashes[t] and _file_sha256(t) == pre_hashes[t] for t in tracks):
                marker.unlink(missing_ok=True)
                ak_files.sync_folder(marker.parent)
            return AlbumGainAction(album=album, status="error", detail=err)
    return AlbumGainAction(album=album, status="changed", track_paths=tuple(tracks))


@dataclass(frozen=True)
class _PendingGain:
    """Validated pending gain undo record loaded from `pending.json`."""

    tracks: tuple[Path, ...]
    prior_undo: Mapping[Path, str | None]


def _load_pending(album: Path, marker: Path) -> _PendingGain | str | None:
    """Parse *marker*; return `_PendingGain`, `None` when not pending, or an error string."""
    try:
        raw = ak_files.read_regular(marker, follow=False)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return str(exc)
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return f"corrupt gain undo marker: {exc}"
    if not isinstance(doc, dict) or not doc.get("pending"):
        return None
    rel_tracks = doc.get("tracks")
    if not isinstance(rel_tracks, list) or not rel_tracks:
        return "gain undo marker has no tracks"
    raw_prior = doc.get("prior_undo")
    prior_map = raw_prior if isinstance(raw_prior, dict) else {}
    resolved: list[Path] = []
    prior_undo: dict[Path, str | None] = {}
    for rel in rel_tracks:
        if not isinstance(rel, str):
            return "gain undo marker has non-string track entry"
        try:
            track_path = ak_files.inside_run_folder(album, rel)
        except (ak_files.OutsideRunFolderError, OSError) as exc:
            return str(exc)
        if not track_path.is_file():
            return f"track missing for gain undo: {rel}"
        resolved.append(track_path)
        prior_val = prior_map.get(rel)
        prior_undo[track_path] = prior_val if isinstance(prior_val, str) else None
    return _PendingGain(tracks=tuple(resolved), prior_undo=prior_undo)


def _undo_prior_history_tracks(
    tracks: Sequence[Path],
    prior_undo: Mapping[Path, str | None],
    mp3gain_bin: str,
    timeout_s: float,
    runner: RunMp3GainFn,
) -> str | None:
    """Revert tracks that had prior `MP3GAIN_UNDO` via exact inverse `-g` step deltas."""
    by_delta: dict[int, list[Path]] = defaultdict(list)
    for track in tracks:
        pre_steps = _parse_undo_steps(prior_undo[track])
        post_steps = _parse_undo_steps(_read_mp3gain_undo(track))
        if pre_steps is None or post_steps is None:
            return f"cannot compute inverse gain steps for {track.name}"
        # Real mp3gain.c stores the running inverse offset (undo_after = undo_before - applied),
        # so the inverse step delta is post_steps - pre_steps.
        delta = post_steps - pre_steps
        if delta != 0:
            by_delta[delta].append(track)
    for delta, group in by_delta.items():
        args = [mp3gain_bin, "-g", str(delta), *(str(track) for track in group)]
        err = _run_mp3gain_cmd(args, timeout_s, runner)
        if err is not None:
            return err
    return None


def undo_album_gain(
    album: Path,
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    which: WhichFn = shutil.which,
    run_mp3gain: RunMp3GainFn | None = None,
    acquire_lock: ak_album.AcquireLock = ak_album.acquire_album_lock,
) -> AlbumGainAction:
    """Undo a pending `th_gain` run on *album* under the album lock."""
    marker = _pending_marker_path(album)
    if not marker.exists():
        return AlbumGainAction(album=album, status="unchanged")

    mp3gain_bin = which("mp3gain")
    if mp3gain_bin is None:
        raise MissingToolError("mp3gain not found on PATH")
    runner = run_mp3gain if run_mp3gain is not None else default_run_mp3gain

    with ak_album.album_lock(album, TAGSMITH_LAYOUT, acquire=acquire_lock):
        marker = _pending_marker_path(album)
        loaded = _load_pending(album, marker)
        if loaded is None:
            return AlbumGainAction(album=album, status="unchanged")
        if isinstance(loaded, str):
            return AlbumGainAction(album=album, status="error", detail=loaded)
        peer_err = _pending_peer_error(album)
        if peer_err is not None:
            return AlbumGainAction(album=album, status="error", detail=peer_err)

        pre_undo_hashes = {track: _file_sha256(track) for track in loaded.tracks}
        no_prior = [t for t in loaded.tracks if loaded.prior_undo[t] is None]
        with_prior = [t for t in loaded.tracks if loaded.prior_undo[t] is not None]
        if no_prior:
            args = [mp3gain_bin, "-u", *(str(track) for track in no_prior)]
            err = _run_mp3gain_cmd(args, timeout_s, runner)
            if err is not None:
                return AlbumGainAction(album=album, status="error", detail=err)
        if with_prior:
            err = _undo_prior_history_tracks(
                with_prior, loaded.prior_undo, mp3gain_bin, timeout_s, runner
            )
            if err is not None:
                return AlbumGainAction(album=album, status="error", detail=err)

        marker.unlink(missing_ok=True)
        ak_files.sync_folder(marker.parent)
        changed_tracks = tuple(
            track
            for track in loaded.tracks
            if _file_sha256(track) != pre_undo_hashes[track]
        )
    if not changed_tracks:
        return AlbumGainAction(album=album, status="unchanged")
    return AlbumGainAction(album=album, status="undone", track_paths=changed_tracks)
