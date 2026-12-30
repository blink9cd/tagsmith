"""Report-only duplicate track and album detection for Tagsmith health scans.

Never modifies, moves, or deletes any audio file. Candidate groups share normalized
`(artist, title)` and duration within `<= 3.0` seconds across distinct paths. Album
pairs with `>= 80%` overlap of the smaller album's tracks are flagged alongside per-group
audio confirmation (`fpcalc` Chromaprint if installed, else `ffmpeg` + `numpy` spectral
correlation).
"""

from __future__ import annotations

import re
import shutil
import subprocess
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Final, Literal, TypeVar

import numpy as np
from mutagen import MutagenError
from mutagen.mp3 import MP3
from numpy.typing import NDArray

import th_located  # noqa: F401 - puts shared libraries (bounded_run) on sys.path
import bounded_run  # noqa: E402 - import follows th_located bootstrap

#: Confirmation classification for a candidate duplicate group.
DuplicateMatchKind = Literal["confirmed_audio", "tag_only"]
#: Confirmation engine used for a candidate duplicate group.
ConfirmationMethod = Literal["fpcalc", "spectral", "none"]
#: Callable seam for executing an external tool (`fpcalc` or `ffmpeg`) with a timeout.
RunCommandFn = Callable[[Sequence[str], float], tuple[int, bytes, bytes]]
#: Callable seam for locating an executable on PATH.
WhichFn = Callable[[str], str | None]

#: Maximum duration difference (seconds) for two tracks to enter the same candidate group.
DURATION_TOLERANCE_S: Final[float] = 3.0
#: Minimum fraction of the smaller album's tracks matched to flag a duplicate album pair.
ALBUM_OVERLAP_THRESHOLD: Final[float] = 0.80
#: Minimum Chromaprint or spectral cosine similarity to label a group `confirmed_audio`.
SIMILARITY_THRESHOLD: Final[float] = 0.85
#: Default per-call subprocess timeout in seconds.
DEFAULT_TIMEOUT_S: Final[float] = 60.0
#: Sample rate (Hz) used for `ffmpeg` spectral confirmation windows.
SPECTRAL_SAMPLE_RATE: Final[int] = 8000
#: Mid-track window duration (seconds) decoded for spectral confirmation.
SPECTRAL_WINDOW_S: Final[float] = 30.0
#: STFT frame size and hop (samples at 8 kHz: 64 ms window, 32 ms hop).
_STFT_SIZE: Final[int] = 512
_STFT_HOP: Final[int] = 256
#: Maximum Chromaprint subfingerprint lag explored to absorb intro trim offsets.
_MAX_LAG: Final[int] = 15
#: Maximum STFT frame lag (~3.07 s at 8 kHz / hop 256) matching `DURATION_TOLERANCE_S`.
_MAX_SPECTRAL_LAG: Final[int] = 96
#: Minimum overlapping frames/subfingerprints required for a valid lag comparison.
_MIN_LAG_OVERLAP: Final[int] = 4
#: Length (seconds) passed to `fpcalc -raw -length`.
_FPCALC_LENGTH_S: Final[int] = 60

#: Parenthetical or bracketed edition/noise tags stripped during normalization.
_NOISE_SEGMENT_RE: Final[re.Pattern[str]] = re.compile(
    r"[\(\[]\s*(?:"
    r"(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?"
    r"|digitally\s+remastered"
    r"|bonus(?:\s+track)?"
    r"|deluxe(?:\s+edition)?"
    r"|special\s+edition"
    r"|anniversary(?:\s+edition)?"
    r"|explicit|clean|reissue|mono|stereo"
    r"|radio\s+edit|album\s+version|single\s+version|original\s+mix"
    r")\s*[\)\]]",
    re.IGNORECASE,
)
#: Non-word characters collapsed to spaces after stripping noise segments.
_PUNCT_RE: Final[re.Pattern[str]] = re.compile(r"[^\w\s]", re.UNICODE)
#: Apostrophes removed directly so contractions stay one token ("don't" -> "dont").
_APOSTROPHE_RE: Final[re.Pattern[str]] = re.compile(r"['\u2019]")


class MissingToolError(RuntimeError):
    """Raised when neither `fpcalc` nor `ffmpeg` is available to confirm candidates."""


@dataclass(frozen=True)
class TrackMeta:
    """Normalized metadata read from one MP3 track for duplicate grouping."""

    album_dir: Path
    path: Path
    artist: str
    title: str
    norm_artist: str
    norm_title: str
    duration_s: float


@dataclass(frozen=True)
class DuplicateGroup:
    """Two or more distinct tracks matching on normalized tag + duration."""

    norm_artist: str
    norm_title: str
    tracks: tuple[TrackMeta, ...]
    match_kind: DuplicateMatchKind
    similarity: float
    method: ConfirmationMethod


@dataclass(frozen=True)
class DuplicateAlbumPair:
    """Two distinct albums sharing at least 80% of the smaller album's tracks."""

    album_a: Path
    album_b: Path
    matched_tracks: int
    smaller_album_tracks: int
    overlap_ratio: float


@dataclass(frozen=True)
class DuplicateReport:
    """Complete report-only duplicate scan outcome."""

    groups: tuple[DuplicateGroup, ...]
    album_pairs: tuple[DuplicateAlbumPair, ...]
    skipped_unreadable: tuple[Path, ...]


def default_run_command(
    args: Sequence[str],
    timeout_s: float,
) -> tuple[int, bytes, bytes]:
    """Run *args* with an explicit *timeout_s* and return `(code, stdout, stderr)`."""
    completed = bounded_run.run_bounded_bytes(list(args), timeout=timeout_s)
    return completed.returncode, completed.stdout, completed.stderr


def _clean_tokens(text: str) -> str:
    """Case-fold, strip apostrophes/punctuation, and collapse whitespace."""
    folded = _APOSTROPHE_RE.sub("", text.casefold())
    cleaned = _PUNCT_RE.sub(" ", folded)
    return " ".join(cleaned.split())


def normalize_tag_text(text: str) -> str:
    """Normalize an artist or title string for duplicate candidate matching."""
    stripped = _NOISE_SEGMENT_RE.sub(" ", text)
    normalized = _clean_tokens(stripped)
    if normalized:
        return normalized
    return _clean_tokens(text)


def chromaprint_similarity(fp_a: Sequence[int], fp_b: Sequence[int]) -> float:
    """Return bit-level Hamming similarity in `[0.0, 1.0]` across small lag offsets."""
    if not fp_a or not fp_b:
        return 0.0
    arr_a = np.asarray([int(v) & 0xFFFFFFFF for v in fp_a], dtype=np.uint32)
    arr_b = np.asarray([int(v) & 0xFFFFFFFF for v in fp_b], dtype=np.uint32)
    min_len = min(arr_a.size, arr_b.size)
    min_overlap = min(min_len, max(_MIN_LAG_OVERLAP, min_len // 2))
    best = 0.0
    for lag in range(-_MAX_LAG, _MAX_LAG + 1):
        start_a, start_b = (lag, 0) if lag >= 0 else (0, -lag)
        overlap = min(arr_a.size - start_a, arr_b.size - start_b)
        if overlap < min_overlap:
            continue
        xor_vals = (
            arr_a[start_a : start_a + overlap] ^ arr_b[start_b : start_b + overlap]
        )
        diff_bits = sum(int(val).bit_count() for val in xor_vals)
        sim = 1.0 - (diff_bits / (32.0 * overlap))
        if sim > best:
            best = sim
    return best


def _log_spectrogram(samples: NDArray[np.float32]) -> NDArray[np.float32] | None:
    """Compute a `(frames, bins)` log-magnitude STFT matrix for 1-D float32 *samples*."""
    if samples.size < _STFT_SIZE:
        return None
    frame_count = 1 + (samples.size - _STFT_SIZE) // _STFT_HOP
    strides = (samples.strides[0] * _STFT_HOP, samples.strides[0])
    frames = np.lib.stride_tricks.as_strided(
        samples, shape=(frame_count, _STFT_SIZE), strides=strides
    )
    window = np.hanning(_STFT_SIZE).astype(np.float32)
    spec = np.fft.rfft(frames * window, axis=1)
    return np.log1p(np.abs(spec)).astype(np.float32)


def spectral_similarity(
    samples_a: NDArray[np.float32],
    samples_b: NDArray[np.float32],
) -> float:
    """Return mean-centered cosine similarity in `[0.0, 1.0]` of two mono 8 kHz signals."""
    spec_a = _log_spectrogram(samples_a)
    spec_b = _log_spectrogram(samples_b)
    if spec_a is None or spec_b is None:
        return 0.0
    min_len = min(spec_a.shape[0], spec_b.shape[0])
    min_overlap = min(min_len, max(_MIN_LAG_OVERLAP, min_len // 2))
    best = 0.0
    for lag in range(-_MAX_SPECTRAL_LAG, _MAX_SPECTRAL_LAG + 1):
        start_a, start_b = (lag, 0) if lag >= 0 else (0, -lag)
        overlap = min(spec_a.shape[0] - start_a, spec_b.shape[0] - start_b)
        if overlap < min_overlap:
            continue
        sub_a = spec_a[start_a : start_a + overlap]
        sub_b = spec_b[start_b : start_b + overlap]
        centered_a = sub_a - float(np.mean(sub_a))
        centered_b = sub_b - float(np.mean(sub_b))
        norm = float(np.linalg.norm(centered_a) * np.linalg.norm(centered_b))
        if norm == 0.0:
            continue
        corr = float(np.sum(centered_a * centered_b) / norm)
        if corr > best:
            best = corr
    return min(1.0, max(0.0, best))


def _first_text(audio: MP3, frame_id: str) -> str:
    """Return the first stripped text value of *frame_id* in *audio*, or empty string."""
    tags = audio.tags
    if tags is None:
        return ""
    frame = tags.get(frame_id)
    if frame is None or not frame.text:
        return ""
    return str(frame.text[0]).strip()


def _read_track_meta(album_dir: Path, path: Path) -> TrackMeta | None:
    """Read normalized `(artist, title, duration)` from *path*, or `None` if unreadable."""
    try:
        audio = MP3(path)
    except (MutagenError, OSError):
        return None
    info = audio.info
    if info is None:  # pragma: no cover - mutagen MP3 always populates info on success
        return None
    artist = _first_text(audio, "TPE1")
    title = _first_text(audio, "TIT2")
    return TrackMeta(
        album_dir=album_dir,
        path=path,
        artist=artist,
        title=title,
        norm_artist=normalize_tag_text(artist),
        norm_title=normalize_tag_text(title),
        duration_s=float(info.length),
    )


def _cluster_candidates(tracks: Sequence[TrackMeta]) -> list[tuple[TrackMeta, ...]]:
    """Group tracks sharing `(norm_artist, norm_title)` within `DURATION_TOLERANCE_S`."""
    buckets: dict[tuple[str, str], list[TrackMeta]] = defaultdict(list)
    for track in tracks:
        if track.norm_artist and track.norm_title:
            buckets[(track.norm_artist, track.norm_title)].append(track)

    clusters: list[tuple[TrackMeta, ...]] = []
    for key in sorted(buckets):
        items = sorted(buckets[key], key=lambda item: (item.duration_s, str(item.path)))
        if len(items) < 2:
            continue
        current: list[TrackMeta] = [items[0]]
        for item in items[1:]:
            if item.duration_s - current[0].duration_s <= DURATION_TOLERANCE_S:
                current.append(item)
            else:
                if len(current) >= 2:
                    clusters.append(tuple(current))
                current = [item]
        if len(current) >= 2:
            clusters.append(tuple(current))
    return clusters


def _compute_album_pairs(
    clusters: Sequence[tuple[TrackMeta, ...]],
    album_track_counts: dict[Path, int],
) -> tuple[DuplicateAlbumPair, ...]:
    """Identify album pairs where `>= 80%` of the smaller album's tracks appear in clusters."""
    pair_tracks: dict[tuple[Path, Path], tuple[set[Path], set[Path]]] = {}
    for cluster in clusters:
        for track_a, track_b in combinations(cluster, 2):
            if track_a.album_dir == track_b.album_dir:
                continue
            if str(track_a.album_dir) < str(track_b.album_dir):
                key = (track_a.album_dir, track_b.album_dir)
                left_path, right_path = track_a.path, track_b.path
            else:
                key = (track_b.album_dir, track_a.album_dir)
                left_path, right_path = track_b.path, track_a.path
            matched_left, matched_right = pair_tracks.setdefault(key, (set(), set()))
            matched_left.add(left_path)
            matched_right.add(right_path)

    pairs: list[DuplicateAlbumPair] = []
    for (alb_a, alb_b), (left_set, right_set) in sorted(
        pair_tracks.items(), key=lambda item: (str(item[0][0]), str(item[0][1]))
    ):
        smaller = min(album_track_counts[alb_a], album_track_counts[alb_b])
        matched = min(len(left_set), len(right_set), smaller)
        ratio = matched / smaller
        if ratio >= ALBUM_OVERLAP_THRESHOLD:
            pairs.append(
                DuplicateAlbumPair(
                    album_a=alb_a,
                    album_b=alb_b,
                    matched_tracks=matched,
                    smaller_album_tracks=smaller,
                    overlap_ratio=ratio,
                )
            )
    return tuple(pairs)


def _extract_fpcalc(
    path: Path,
    fpcalc_bin: str,
    timeout_s: float,
    runner: RunCommandFn,
) -> list[int] | None:
    """Run `fpcalc -raw` on *path* and parse its integer fingerprint vector."""
    args = [fpcalc_bin, "-raw", "-length", str(_FPCALC_LENGTH_S), str(path)]
    try:
        code, stdout, _stderr = runner(args, timeout_s)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if code != 0:
        return None
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        if line.startswith("FINGERPRINT="):
            raw = line.split("=", 1)[1].strip()
            if not raw:
                return None
            try:
                return [int(token) for token in raw.split(",")]
            except ValueError:
                return None
    return None


def _extract_spectral_pcm(
    track: TrackMeta,
    ffmpeg_bin: str,
    timeout_s: float,
    runner: RunCommandFn,
) -> NDArray[np.float32] | None:
    """Decode a 30-second mid-track mono 8 kHz float32 window from *track*."""
    start_s = max(0.0, (track.duration_s - SPECTRAL_WINDOW_S) / 2.0)
    args = [
        ffmpeg_bin,
        "-v",
        "error",
        "-ss",
        f"{start_s:.3f}",
        "-t",
        f"{SPECTRAL_WINDOW_S:.3f}",
        "-i",
        str(track.path),
        "-ac",
        "1",
        "-ar",
        str(SPECTRAL_SAMPLE_RATE),
        "-f",
        "f32le",
        "pipe:1",
    ]
    try:
        code, stdout, _stderr = runner(args, timeout_s)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if code != 0 or len(stdout) < _STFT_SIZE * 4:
        return None
    usable = len(stdout) - (len(stdout) % 4)
    return np.frombuffer(stdout[:usable], dtype="<f4")


#: Maximum candidate cluster size confirmed pairwise; larger clusters stay `tag_only`.
MAX_CONFIRM_CLUSTER_SIZE: Final[int] = 32
_FeatureT = TypeVar("_FeatureT")


def _confirm_cluster(
    cluster: tuple[TrackMeta, ...],
    method: ConfirmationMethod,
    extract: Callable[[TrackMeta], _FeatureT | None],
    compare: Callable[[_FeatureT, _FeatureT], float],
) -> list[DuplicateGroup]:
    """Confirm one candidate cluster without tainting unmatched tracks."""
    artist, title = cluster[0].norm_artist, cluster[0].norm_title
    if len(cluster) > MAX_CONFIRM_CLUSTER_SIZE:
        return [DuplicateGroup(artist, title, cluster, "tag_only", 0.0, method)]
    features = {track.path: extract(track) for track in cluster}
    pair_sims: dict[tuple[Path, Path], float] = {}
    confirmed_paths: set[Path] = set()
    best_all = 0.0
    best_confirmed = 0.0
    for track_a, track_b in combinations(cluster, 2):
        feat_a = features[track_a.path]
        feat_b = features[track_b.path]
        if feat_a is not None and feat_b is not None:
            sim = compare(feat_a, feat_b)
            pair_sims[(track_a.path, track_b.path)] = sim
            best_all = max(best_all, sim)
            if sim >= SIMILARITY_THRESHOLD:
                confirmed_paths.add(track_a.path)
                confirmed_paths.add(track_b.path)
                best_confirmed = max(best_confirmed, sim)

    if not confirmed_paths:
        return [DuplicateGroup(artist, title, cluster, "tag_only", best_all, method)]

    confirmed = tuple(t for t in cluster if t.path in confirmed_paths)
    groups = [
        DuplicateGroup(
            artist, title, confirmed, "confirmed_audio", best_confirmed, method
        )
    ]
    leftover = tuple(t for t in cluster if t.path not in confirmed_paths)
    if len(leftover) >= 2:
        leftover_best = max(
            (
                pair_sims.get((a.path, b.path), 0.0)
                for a, b in combinations(leftover, 2)
            ),
            default=0.0,
        )
        groups.append(
            DuplicateGroup(artist, title, leftover, "tag_only", leftover_best, method)
        )
    return groups


def detect_duplicates(
    tracks: Sequence[tuple[Path, Path]],
    *,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    which: WhichFn = shutil.which,
    run_command: RunCommandFn | None = None,
) -> DuplicateReport:
    """Group duplicate track/album candidates and confirm audio without modifying files."""
    seen_paths: set[Path] = set()
    metas: list[TrackMeta] = []
    skipped: list[Path] = []
    album_counts: dict[Path, int] = defaultdict(int)

    for album_dir, path in tracks:
        resolved = path.resolve()
        if resolved in seen_paths:
            continue
        seen_paths.add(resolved)
        meta = _read_track_meta(album_dir, path)
        if meta is None:
            skipped.append(path)
            continue
        metas.append(meta)
        album_counts[album_dir] += 1

    clusters = _cluster_candidates(metas)
    if not clusters:
        return DuplicateReport((), (), tuple(skipped))

    runner = run_command if run_command is not None else default_run_command
    fpcalc_bin = which("fpcalc")
    groups: list[DuplicateGroup] = []
    if fpcalc_bin is not None:
        for cluster in clusters:
            groups.extend(
                _confirm_cluster(
                    cluster,
                    "fpcalc",
                    lambda t: _extract_fpcalc(t.path, fpcalc_bin, timeout_s, runner),
                    chromaprint_similarity,
                )
            )
    else:
        ffmpeg_bin = which("ffmpeg")
        if ffmpeg_bin is None:
            raise MissingToolError("neither fpcalc nor ffmpeg found on PATH")
        for cluster in clusters:
            groups.extend(
                _confirm_cluster(
                    cluster,
                    "spectral",
                    lambda t: _extract_spectral_pcm(t, ffmpeg_bin, timeout_s, runner),
                    spectral_similarity,
                )
            )

    confirmed = [g.tracks for g in groups if g.match_kind == "confirmed_audio"]
    return DuplicateReport(
        tuple(groups), _compute_album_pairs(confirmed, album_counts), tuple(skipped)
    )
