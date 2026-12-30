# `tagsmith health` (`health.py`)

Library-wide and single-album MP3 health checker and reversible fixer. Runs four checks:

1. **Audio integrity (`integrity`, scan only):** decodes every MP3 via `ffmpeg` to catch
   corrupt/truncated files and analyzes high-bitrate (>= 256 kbps, >= 44.1 kHz) tracks
   with an FFT cutoff check for suspected fake 320s.
2. **MP3Gain (`gain`, scan / apply / undo):** checks APEv2 `MP3GAIN_UNDO`,
   `REPLAYGAIN_ALBUM_GAIN`, and `REPLAYGAIN_ALBUM_PEAK` against the target loudness
   (default 99.0 dB), recognizes clip-limited albums as clean, applies lossless
   clip-guarded `mp3gain -a -k -d <delta>` under the album lock, and reverses via
   inverse `mp3gain -g <steps>` when prior `MP3GAIN_UNDO` history exists or
   `mp3gain -u` otherwise.
3. **Duplicates (`duplicates`, scan on `--library` only):** groups tracks by normalized
   `(artist, title)` and duration (±3 s), flags album pairs with >= 80% track overlap,
   and confirms audio via `fpcalc` if installed or `ffmpeg` + `numpy` spectral
   correlation. Strictly report-only.
4. **Genre vocabulary (`genres`, scan / apply / undo):** tallies every `TCON` value,
   highlights near-duplicates, flags non-canonical genres, and applies explicit
   `[genres.map]` rewrites backed by raw ID3 tag-section snapshots for exact byte-for-byte
   undo.

## Prerequisites

- Python >= 3.12 with `mutagen` and `numpy` installed (see `pyproject.toml`).
- `ffmpeg` on `PATH` for `--check integrity` (and for `--check duplicates` when `fpcalc`
  is absent).
- `mp3gain` on `PATH` for `--mode apply` / `--mode undo` with `--check gain`.
- Optional `[health]` and `[genres]` tables in `rules.toml`.

## Usage

```text
python health.py (--library <dir> | --album <dir>)
                 [--mode {scan,apply,undo}]
                 [--check CHECK] [--rules <path>]
                 [--dry-run] [--changed-list <path>]
                 [--progress-lines] [--json]
```

## Options

| Option | Required | Default | Description |
| --- | --- | --- | --- |
| `--library` | One of `--library` / `--album` | - | Root directory of the music library (`<library>/<Artist>/<Album>`). |
| `--album` | One of `--library` / `--album` | - | Single album directory containing MP3 files. |
| `--mode` | No | `scan` | `scan` (read-only), `apply` (write fixes), or `undo` (revert fixes). |
| `--check` | No | all applicable | Repeatable or comma-separated from `integrity`, `gain`, `duplicates`, `genres`. |
| `--rules` | No | XDG default | Path to `rules.toml`; uses built-in defaults when omitted. |
| `--dry-run` | No | off | `apply` only: preview changes without modifying disk. |
| `--changed-list` | No | none | `apply` and `undo` only: write absolute paths of modified MP3s (one per line); refused with `--dry-run`. |
| `--progress-lines` | No | off | Emit per-album progress and append album undo state to the final counts line on `--album` runs; refused with `--json`. |
| `--json` | No | off | Emit the mode report as structured JSON on stdout; refused with `--progress-lines`. |
| `--help` | No | - | Show CLI usage and prerequisites, then exit `0`. |

## Counts Line

Text output always ends with a single counts line:

- `scan`: `albums <N> · corrupt <N> · fake320 <N> · gain <N> · duplicates <N> · genres <N> · unmapped <N> · errors <N>`
- `apply`: `changed <N> · unchanged <N> · errors <N>`
- `undo`: `undone <N> · unchanged <N> · errors <N>`

With `--album --progress-lines`, `· undo tags <0|1> · undo art <0|1>` is appended (followed
by `· undo identify <0|1>` when an identify run holds the newest pending undo).

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Clean run (scan findings alone do not fail exit status). |
| `1` | One or more track or album errors occurred. |
| `2` | Cannot run: invalid options, missing external tool, lock held, or unreadable target. |
| `3` | Changed-list record could not be written (`--changed-list` failure). |
| `130` | Interrupted by `KeyboardInterrupt`. |
