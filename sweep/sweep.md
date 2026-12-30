# `tagsmith sweep` (`sweep.py`)

Library-wide CLI for read-only scanning, resumable per-album tag apply sweeps, and
library-wide backup acceptance.

## Prerequisites

- Python >= 3.12 with `mutagen` installed (see `pyproject.toml`).
- Music library laid out as `<library>/<Artist>/<Album>` containing MP3 files.
- Optional rules file at `$XDG_CONFIG_HOME/tagsmith/rules.toml` (falling back to
  `~/.config/tagsmith/rules.toml`), or pass `--rules <path>`. When no rules file exists
  at the default path, `tagsmith` runs with built-in safe defaults (no field removals and
  report-only character checks).

## Usage

```text
python sweep.py --library <dir> [--mode {scan,apply,accept}]
                [--rules <path>] [--dry-run] [--limit <n>]
                [--pause-seconds <sec>] [--stop-after <n>]
                [--restart] [--changed-list <path>] [--json]
```

## Options

| Option | Required | Default | Description |
| --- | --- | --- | --- |
| `--library` | Yes | - | Root directory of the music library (`<library>/<Artist>/<Album>`). |
| `--mode` | No | `scan` | Operation mode: `scan`, `apply`, or `accept`. |
| `--rules` | No | XDG default | `scan` and `apply` only: path to `rules.toml`. |
| `--dry-run` | No | off | `apply` and `accept` only: preview without modifying disk or ledger. |
| `--limit` | No | none | `apply` only: stop after visiting at most this many dirty albums. |
| `--pause-seconds` | No | `0.0` | `apply` only: seconds to pause between visited albums. |
| `--stop-after` | No | none | `apply` only: stop after this many consecutive album failures or timeouts. |
| `--restart` | No | off | `apply` only: ignore prior ledger records and start fresh. |
| `--changed-list` | No | none | `apply` only: write union of modified MP3 absolute paths (one per line) for downstream library tools; refused with `--dry-run`. A renamed track is listed under its new name. |
| `--json` | No | off | Emit the mode report as structured JSON on stdout. |
| `--help` | No | - | Show CLI usage, auto-derived defaults, and prerequisites. |

## Modes

- **`scan`**: Fast, read-only, in-process walk via `library_walk` (skipping symbolic
  links and junctions; zero locks or `.tagsmith/` folders created). Aggregates
  non-standard ID3 fields (key, track count, album count, rule action, and up to 3
  escaped sample values), untypable characters (kind, occurrence count, track count,
  rule action, and up to 3 examples, plus `unmappable` counts), and album consistency
  findings (check, finding count, album count, action, and up to 3 example messages; the
  `consistency` list in `--json`). Folder notices count under `filenames` with the
  `report` action. An album with an unreadable track gets no consistency pass, since
  the album checks would misjudge it without that track; the track's error is listed.
- **`apply`**: Holds `$XDG_STATE_HOME/tagsmith/sweep/ledger-<16hex>.lock`, records
  visited and clean albums along with `rules_digest` in
  `$XDG_STATE_HOME/tagsmith/sweep/ledger-<16hex>.jsonl`, pre-scans candidate albums
  in-process to skip clean albums without spawning a child or creating `.tagsmith/`,
  and invokes `album/album.py --mode apply` on dirty albums. The pre-scan judges each
  album as the album CLI does, so an album needing only consistency writes (or an
  opt-in rename) is visited too; report-only findings leave an album clean. It reads
  only tags, never hashing audio. On resume, albums already recorded as complete under
  the same `rules_digest` are skipped unless `--restart` is set or `rules.toml`
  changes. Before each album it visits it prints a progress line to stderr, such as
  `[611/1623] Artist/Album · 29m elapsed · about 48m left`: the estimate appears after
  the first few albums visited and averages only those, not the albums skipped as clean
  or done (`ak_progress` in `../album_kit/album_kit.md`).
- **`accept`**: Holds the sweep lock and walks the library via `ak_accept.accept_library`
  to archive manifests to `$XDG_STATE_HOME/tagsmith/accepted/` and remove `.tagsmith/`
  backup folders across every eligible album. An album reached through a link is named,
  counted as skipped, and left alone.

## Consistency Checks

The sweep reads the same `rules.toml` as `tagsmith album`, whose companion doc
(`album/album.md`, "Consistency Checks") describes the `[consistency]` and
`[capitalization]` tables. In short:

- A rules file without `[consistency]` keeps every consistency
  check report-only, so a sweep with it changes nothing new.
- `rename_tracks` is opt-in; without it no track is renamed.
- Folder notices are report-only: the sweep never moves or renames a folder.
- Under `tag_versions = "fix"`, a `TIME` frame, and any `TYER` or `TDAT` that cannot be
  consolidated, stays in the ID3v2.4 tag.
- With `disc_numbers = "ignore"`, a track with no usable disc number on a multi-disc
  album produces no finding.
- Undo (`tagsmith album --mode undo`) finds a renamed track itself, and refuses rather
  than guessing when its audio is shared with another file.

Both tables are part of the rules digest, so changing either makes the next `apply`
revisit albums the ledger recorded under the old rules.

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Success (all scanned, visited, or accepted albums finished with no errors). |
| `1` | One or more albums errored, were refused, or hit `--stop-after`. |
| `2` | Could not run (invalid options, missing library, sweep lock held, invalid `--changed-list`, etc.). |
| `3` | Work began, but the ledger, `--changed-list`, or stdout/stderr report could not be written. |
| `130` | Interrupted by `Ctrl-C` (`SIGINT`). |
