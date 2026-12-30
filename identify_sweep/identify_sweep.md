# `tagsmith identify-sweep` (`identify_sweep.py`)

Library-wide MusicBrainz/AcoustID identification CLI: an offline scan of MBID state and
pending proposals, an online find sweep paced across albums by one shared
`MusicBrainzPacer`, a strictly offline apply sweep restricted to clear winners
(`auto_pick_mbid` non-null) behind explicit opt-in, and a library-wide `accept` that
archives `.tagsmith-identify/` manifests and removes backup folders.

## Prerequisites

- Python >= 3.12 with `mutagen` installed (see `pyproject.toml`).
- Music library laid out as `<library>/<Artist>/<Album>` containing MP3 files.
- Optional `fpcalc` (Chromaprint) on `PATH` and `acoustid_api_key` in mode-`0600`
  `sources.toml` (falling back to `$XDG_CONFIG_HOME/albumsmith/secrets.toml`) for audio
  fingerprinting; `--mode find` falls back to MusicBrainz release search when absent.
- Optional `[identify]` table in `rules.toml`. Only `--mode find` uses the network.

## Usage

```text
python identify_sweep.py --library <dir> [--mode {scan,find,apply,accept}]
                         [--rules <path>] [--sources <path>] [--auto-apply]
                         [--force] [--dry-run] [--limit <n>]
                         [--pause-seconds <sec>] [--stop-after <n>]
                         [--restart] [--changed-list <path>] [--json]
```

## Options

| Option | Required | Default | Description |
| --- | --- | --- | --- |
| `--library` | Yes | - | Root directory of the music library (`<library>/<Artist>/<Album>`). |
| `--mode` | No | `scan` | `scan`, `find`, `apply`, or `accept`. |
| `--rules` | No | XDG default | `scan`, `find`, and `apply`: path to `rules.toml`; built-in safe defaults when absent. |
| `--sources` | No | beside `--rules`, else XDG default | `find` only: path to mode-`0600` `sources.toml` holding `acoustid_api_key`. |
| `--auto-apply` | No | off | `apply` only: opt in to applying clear-winner proposals without `[identify].auto_apply = true` in `rules.toml`. |
| `--force` | No | off | `find` only: search even albums that already carry consistent MBIDs. |
| `--dry-run` | No | off | `apply` and `accept`: preview without modifying disk or the ledger. |
| `--limit` | No | none | `find` and `apply`: stop after visiting at most this many albums. |
| `--pause-seconds` | No | `0.0` | `find` and `apply`: seconds to pause between visited albums. |
| `--stop-after` | No | none | `find` and `apply`: stop after this many consecutive album failures. |
| `--restart` | No | off | `find` and `apply`: ignore prior ledger records and start fresh. |
| `--changed-list` | No | none | `apply` only: write absolute paths of changed MP3s (one per line); refused with `--dry-run`. |
| `--json` | No | off | Emit the mode report as structured JSON on stdout. |

A misplaced option is refused with exit `2`, naming the modes that take it.

## Modes

- **`scan`**: offline and read-only. Counts albums carrying consistent MusicBrainz IDs,
  albums missing or carrying inconsistent MBIDs, and albums holding pending
  `.tagsmith-identify/.proposal/proposal.json` records (including unreadable proposals).
  Takes no lock and writes nothing. Linked albums are skipped and reported; unreadable
  albums are recorded as errors while the scan continues.
- **`find`**: the sole online pass. Constructs one shared `MusicBrainzPacer` for the
  whole sweep so MusicBrainz's 1.0 s minimum monotonic spacing holds across album
  boundaries, with bounded retry on HTTP 429/503. Albums already carrying consistent
  MBIDs are recorded `clean` and skipped unless `--force` is passed. Candidate proposals
  are saved atomically under `.tagsmith-identify/.proposal/proposal.json`. Outcomes are
  recorded in `ledger-<16hex>-find.jsonl` so subsequent runs resume unless `--restart`
  is passed.
- **`apply`**: strictly offline over existing `.tagsmith-identify/.proposal/proposal.json`
  files. Refuses with exit code `2` unless `[identify].auto_apply = true` in `rules.toml`
  or `--auto-apply` is explicitly supplied. Applies only clear winners where
  `auto_pick_mbid` is non-null (matching that candidate's MBID), leaving ambiguous or
  low-confidence proposals untouched for per-album review with `tagsmith identify`.
  Supports `--dry-run`, `--changed-list`, `--limit`, `--pause-seconds`, `--stop-after`,
  and `--restart`.
- **`accept`**: walks non-linked albums under the identify-sweep lock, archives each
  album's `.tagsmith-identify/` manifests under `$XDG_STATE_HOME/tagsmith-identify/accepted/`,
  and removes `.tagsmith-identify/`.

## Ledgers

State lives under `$XDG_STATE_HOME/tagsmith-identify/sweep/`: the apply ledger
`ledger-<16hex>.jsonl` and the find ledger `ledger-<16hex>-find.jsonl`, each with a lock
file beside it. Records carry the `[identify]` settings digest, so changing `[identify]`
in `rules.toml` invalidates prior ledger entries.

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Done, nothing failed. |
| `1` | One or more albums failed, or `--stop-after` halted the sweep. |
| `2` | Cannot run: bad options/config, `--mode apply` without opt-in, unlistable library, or sweep lock held. |
| `3` | Ledger, `--changed-list`, or report could not be written. |
| `130` | Interrupted cleanly. |

## Sample

See `samples/README.md` for a quick synthetic hand-verification walk-through.
