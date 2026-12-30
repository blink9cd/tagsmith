"""Audio integrity checks for Tagsmith health scans.

Detects two classes of MP3 problems without modifying any audio file:
1. Corrupt or truncated files (zero-byte, unparseable by `mutagen`, or failing a full
   `ffmpeg -v error -i <mp3> -f null -` frame decode).
2. Suspected "fake 320s": high-bitrate tracks (>= 256 kbps, >= 44.1 kHz) whose mean
   FFT log-power spectrum shows active mid-band energy (8-14 kHz) alongside a steep
   low-pass shelf (>= 35 dB drop above 16.5 kHz).
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import numpy as np
from mutagen import MutagenError
from mutagen.mp3 import MP3
from numpy.typing import NDArray

import th_located  # noqa: F401 - puts shared libraries (bounded_run) on sys.path
import bounded_run  # noqa: E402 - import follows th_located bootstrap

#: Integrity verdict for a single MP3 track.
IntegrityStatus = Literal["ok", "corrupt", "suspected_fake_320", "error"]
#: Callable seam for executing an external ffmpeg command with an explicit timeout.
RunFfmpegFn = Callable[[Sequence[str], float], tuple[int, bytes, bytes]]
#: Callable seam for locating an executable on PATH.
WhichFn = Callable[[str], str | None]

#: Default per-call subprocess timeout in seconds.
DEFAULT_TIMEOUT_S: Final[float] = 60.0
#: Minimum MP3 bitrate (kbps) eligible for the fake-320 spectral check.
DEFAULT_FAKE_320_MIN_KBPS: Final[int] = 256
#: Frequency (Hz) above which a steep energy drop signals a low-pass transcode.
DEFAULT_FAKE_320_CUTOFF_HZ: Final[int] = 16500
#: Minimum sample rate (Hz) required to inspect energy above 16.5 kHz.
MIN_SAMPLE_RATE_HZ: Final[int] = 44100
#: Length (seconds) of each sampled PCM window for fake-320 analysis.
WINDOW_DURATION_S: Final[float] = 5.0
#: Maximum number of evenly spaced windows decoded per track.
MAX_WINDOWS: Final[int] = 3
#: Mid-band reference bounds (Hz) used to verify active upper-mid audio content.
MID_BAND_LOW_HZ: Final[float] = 8000.0
MID_BAND_HIGH_HZ: Final[float] = 14000.0
#: Minimum mid-band mean log-power (dB) required before flagging a high-band drop.
MIN_MID_BAND_DB: Final[float] = -80.0
#: Minimum mid-to-high band drop (dB) that flags a suspected fake 320.
DROP_THRESHOLD_DB: Final[float] = 35.0
#: FFT frame size (samples) for spectral analysis.
FFT_SIZE: Final[int] = 4096
#: Power floor added before log10 to avoid log(0) on silent frames.
_POWER_EPS: Final[float] = 1e-12


class MissingToolError(RuntimeError):
    """Raised when a required external binary (`ffmpeg`) is not available on PATH."""


@dataclass(frozen=True)
class TrackIntegrity:
    """Integrity scan outcome for a single MP3 file."""

    path: Path
    status: IntegrityStatus
    bitrate_kbps: int
    detail: str | None = None


def default_run_ffmpeg(
    args: Sequence[str],
    timeout_s: float,
) -> tuple[int, bytes, bytes]:
    """Execute *args* with an explicit *timeout_s* and return `(code, stdout, stderr)`."""
    completed = bounded_run.run_bounded_bytes(list(args), timeout=timeout_s)
    return completed.returncode, completed.stdout, completed.stderr


def compute_window_starts(duration_s: float) -> list[float]:
    """Return up to `MAX_WINDOWS` evenly spaced start offsets (seconds) within *duration_s*."""
    if duration_s <= 0.0:
        return []
    if duration_s <= WINDOW_DURATION_S:
        return [0.0]
    count = min(MAX_WINDOWS, max(1, int(duration_s // WINDOW_DURATION_S)))
    if count == 1:
        return [(duration_s - WINDOW_DURATION_S) / 2.0]
    usable = duration_s - WINDOW_DURATION_S
    step = usable / (count + 1)
    return [step * (idx + 1) for idx in range(count)]


def _band_linear_power(
    samples: NDArray[np.float32],
    sample_rate: int,
    cutoff_hz: int = DEFAULT_FAKE_320_CUTOFF_HZ,
) -> tuple[float, float] | None:
    """Return linear `(mid_power, high_power)` for mono float32 *samples*, or `None`."""
    frame_count = samples.size // FFT_SIZE
    if frame_count < 1:
        return None
    freqs = np.fft.rfftfreq(FFT_SIZE, d=1.0 / sample_rate)
    mid_mask = (freqs >= MID_BAND_LOW_HZ) & (freqs <= MID_BAND_HIGH_HZ)
    high_mask = freqs > float(cutoff_hz)
    if not np.any(mid_mask) or not np.any(high_mask):
        return None

    trimmed = samples[: frame_count * FFT_SIZE].reshape((frame_count, FFT_SIZE))
    window = np.hanning(FFT_SIZE).astype(np.float32)
    scale = float(np.sum(window)) / 2.0
    spectrum = np.fft.rfft(trimmed * window, axis=1) / scale
    mean_power = np.mean(np.abs(spectrum) ** 2, axis=0)
    return float(np.mean(mean_power[mid_mask])), float(np.mean(mean_power[high_mask]))


def analyze_pcm_cutoff(
    samples: NDArray[np.float32],
    sample_rate: int,
    cutoff_hz: int = DEFAULT_FAKE_320_CUTOFF_HZ,
) -> tuple[float, float] | None:
    """Return `(mid_band_db, high_band_db)` for mono float32 *samples*, or `None` if invalid."""
    powers = _band_linear_power(samples, sample_rate, cutoff_hz=cutoff_hz)
    if powers is None:
        return None
    mid_power, high_power = powers
    # Average linear power within each band before converting to dB so sparse
    # tonal energy is not drowned out by silent inter-harmonic bins.
    mid_db = float(10.0 * np.log10(mid_power + _POWER_EPS))
    high_db = float(10.0 * np.log10(high_power + _POWER_EPS))
    return mid_db, high_db


def _first_diagnostic_line(stderr_bytes: bytes) -> str:
    """Return the first non-empty line decoded from *stderr_bytes*, or an empty string."""
    text = stderr_bytes.decode("utf-8", errors="replace")
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line:
            return line
    return ""


def _read_mp3_info(path: Path) -> tuple[int, int, float] | TrackIntegrity:
    """Return `(bitrate_kbps, sample_rate, duration_s)` or a fast-fail `TrackIntegrity`."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        return TrackIntegrity(
            path=path, status="corrupt", bitrate_kbps=0, detail=str(exc)
        )
    if size == 0:
        return TrackIntegrity(
            path=path, status="corrupt", bitrate_kbps=0, detail="empty file"
        )
    try:
        audio = MP3(path)
    except (MutagenError, OSError) as exc:
        return TrackIntegrity(
            path=path,
            status="corrupt",
            bitrate_kbps=0,
            detail=f"unreadable MP3: {exc}",
        )
    info = audio.info
    if info is None:  # pragma: no cover - mutagen MP3 always populates info on success
        return TrackIntegrity(
            path=path, status="corrupt", bitrate_kbps=0, detail="missing MPEG header"
        )
    bitrate_kbps = int(round(info.bitrate / 1000))
    return bitrate_kbps, int(info.sample_rate), float(info.length)


def _run_full_decode(
    path: Path,
    ffmpeg_bin: str,
    bitrate_kbps: int,
    timeout_s: float,
    runner: RunFfmpegFn,
) -> TrackIntegrity | None:
    """Decode *path* audio stream to null via `ffmpeg`; return issue on failure."""
    args = [ffmpeg_bin, "-v", "error", "-i", str(path), "-vn", "-f", "null", "-"]
    try:
        code, _stdout, stderr = runner(args, timeout_s)
    except subprocess.TimeoutExpired:
        return TrackIntegrity(
            path=path,
            status="error",
            bitrate_kbps=bitrate_kbps,
            detail=f"ffmpeg decode timed out after {timeout_s:g}s",
        )
    except OSError as exc:
        return TrackIntegrity(
            path=path,
            status="error",
            bitrate_kbps=bitrate_kbps,
            detail=str(exc),
        )
    first_line = _first_diagnostic_line(stderr)
    if code != 0 or first_line:
        detail = first_line or f"ffmpeg exited with code {code}"
        return TrackIntegrity(
            path=path,
            status="corrupt",
            bitrate_kbps=bitrate_kbps,
            detail=detail,
        )
    return None


def _check_fake_320(
    path: Path,
    ffmpeg_bin: str,
    bitrate_kbps: int,
    sample_rate: int,
    duration_s: float,
    cutoff_hz: int,
    timeout_s: float,
    runner: RunFfmpegFn,
) -> TrackIntegrity:
    """Sample mono PCM windows and flag a suspected fake 320 when high-band energy drops."""
    mid_powers: list[float] = []
    high_powers: list[float] = []
    window_errors: list[str] = []
    for start_s in compute_window_starts(duration_s):
        win_len = min(WINDOW_DURATION_S, duration_s)
        args = [
            ffmpeg_bin,
            "-v",
            "error",
            "-ss",
            f"{start_s:.3f}",
            "-t",
            f"{win_len:.3f}",
            "-i",
            str(path),
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-f",
            "f32le",
            "pipe:1",
        ]
        try:
            code, stdout, stderr = runner(args, timeout_s)
        except subprocess.TimeoutExpired:
            window_errors.append(f"ffmpeg PCM extract timed out after {timeout_s:g}s")
            continue
        except OSError as exc:
            window_errors.append(str(exc))
            continue
        if code != 0:
            first_line = _first_diagnostic_line(stderr)
            window_errors.append(first_line or f"ffmpeg exited with code {code}")
            continue
        if len(stdout) < FFT_SIZE * 4:
            continue
        usable_bytes = len(stdout) - (len(stdout) % 4)
        samples = np.frombuffer(stdout[:usable_bytes], dtype="<f4")
        measured = _band_linear_power(samples, sample_rate, cutoff_hz=cutoff_hz)
        if measured is not None:
            mid_powers.append(measured[0])
            high_powers.append(measured[1])

    if not mid_powers:
        if window_errors:
            return TrackIntegrity(
                path=path,
                status="error",
                bitrate_kbps=bitrate_kbps,
                detail=f"fake-320 check failed on all windows: {window_errors[0]}",
            )
        return TrackIntegrity(path=path, status="ok", bitrate_kbps=bitrate_kbps)

    # Average band power in the linear domain across windows before converting to dB.
    mean_mid = float(10.0 * np.log10(float(np.mean(mid_powers)) + _POWER_EPS))
    mean_high = float(10.0 * np.log10(float(np.mean(high_powers)) + _POWER_EPS))
    drop_db = mean_mid - mean_high
    if mean_mid >= MIN_MID_BAND_DB and drop_db >= DROP_THRESHOLD_DB:
        detail = (
            f"spectral drop {drop_db:.1f} dB above {cutoff_hz} Hz "
            f"(mid {mean_mid:.1f} dB, high {mean_high:.1f} dB)"
        )
        return TrackIntegrity(
            path=path,
            status="suspected_fake_320",
            bitrate_kbps=bitrate_kbps,
            detail=detail,
        )
    if window_errors:
        return TrackIntegrity(
            path=path,
            status="error",
            bitrate_kbps=bitrate_kbps,
            detail=(
                f"fake-320 check failed on {len(window_errors)} window(s): "
                f"{window_errors[0]}"
            ),
        )
    return TrackIntegrity(path=path, status="ok", bitrate_kbps=bitrate_kbps)


def check_track_integrity(
    path: Path,
    *,
    min_kbps: int = DEFAULT_FAKE_320_MIN_KBPS,
    cutoff_hz: int = DEFAULT_FAKE_320_CUTOFF_HZ,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    which: WhichFn = shutil.which,
    run_ffmpeg: RunFfmpegFn | None = None,
) -> TrackIntegrity:
    """Check one MP3 file for corruption/truncation and suspected fake-320 transcoding."""
    info = _read_mp3_info(path)
    if isinstance(info, TrackIntegrity):
        return info
    bitrate_kbps, sample_rate, duration_s = info

    ffmpeg_bin = which("ffmpeg")
    if ffmpeg_bin is None:
        raise MissingToolError("ffmpeg not found on PATH")
    runner = run_ffmpeg if run_ffmpeg is not None else default_run_ffmpeg

    decode_err = _run_full_decode(path, ffmpeg_bin, bitrate_kbps, timeout_s, runner)
    if decode_err is not None:
        return decode_err

    if bitrate_kbps < min_kbps or sample_rate < MIN_SAMPLE_RATE_HZ:
        return TrackIntegrity(path=path, status="ok", bitrate_kbps=bitrate_kbps)

    return _check_fake_320(
        path,
        ffmpeg_bin,
        bitrate_kbps,
        sample_rate,
        duration_s,
        cutoff_hz,
        timeout_s,
        runner,
    )


def check_tracks_integrity(
    paths: Sequence[Path],
    *,
    min_kbps: int = DEFAULT_FAKE_320_MIN_KBPS,
    cutoff_hz: int = DEFAULT_FAKE_320_CUTOFF_HZ,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    which: WhichFn = shutil.which,
    run_ffmpeg: RunFfmpegFn | None = None,
) -> tuple[TrackIntegrity, ...]:
    """Check a sequence of MP3 paths for corruption and suspected fake-320 transcodes."""
    if not paths:
        return ()
    if which("ffmpeg") is None:
        raise MissingToolError("ffmpeg not found on PATH")
    return tuple(
        check_track_integrity(
            path,
            min_kbps=min_kbps,
            cutoff_hz=cutoff_hz,
            timeout_s=timeout_s,
            which=which,
            run_ffmpeg=run_ffmpeg,
        )
        for path in paths
    )
