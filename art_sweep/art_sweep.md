# `tagsmith art-sweep` (`art_sweep.py`)

Library-wide cover-art CLI: a read-only scan, a find sweep that collects proposals under
each source's rate limit, a resumable apply sweep for the picture-unchanged fixes, and a
library-wide `accept` that archives art manifests and removes `.tagsmith-art/` backup
folders. It mirrors `tagsmith sweep` and drives `tagsmith art` (`art/art.md`) for each
album. Confirming a pending cover proposal stays a per-album choice, made with
`tagsmith art --album <dir>`.

## Prerequisites

- Python >= 3.12 with `mutagen` and `Pillow` installed (see `pyproject.toml`).
- Music library laid out as `<library>/<Artist>/<Album>` containing MP3 files.
- `jpegtran` (libjpeg-turbo 2.1 or later) for the lossless JPEG strip (e.g.
  `brew install jpeg-turbo`, `apt install libjpeg-turbo-progs`, or
  `dnf install libjpeg-turbo-utils`). Without it, JPEG strips are
  reported as skipped and the sweep carries on.
- Optional `[art]` table in `rules.toml`, and `sources.toml` beside it (mode 600) for the
  Discogs token and the per-source switches (`art/art.md` describes both). Only
  `--mode find` uses the network.

## Usage

```text
python art_sweep.py --library <dir> [--mode {scan,find,apply,accept}]
                    [--rules <path>] [--sources <path>] [--dry-run]
                    [--limit <n>] [--pause-seconds <sec>] [--stop-after <n>]
                    [--restart] [--changed-list <path>] [--json]
```

## Options

| Option | Required | Default | Description |
| --- | --- | --- | --- |
| `--library` | Yes | - | Root directory of the music library (`<library>/<Artist>/<Album>`). |
| `--mode` | No | `scan` | `scan`, `find`, `apply`, or `accept`. |
| `--rules` | No | XDG default | `scan`, `find`, and `apply`: path to `rules.toml`; built-in safe defaults when there is none. |
| `--sources` | No | beside `--rules`, else XDG default | `find` only: path to `sources.toml`. |
| `--dry-run` | No | off | `apply` and `accept`: preview without modifying disk or the ledger. |
| `--limit` | No | none | `find` and `apply`: stop after visiting at most this many albums. |
| `--pause-seconds` | No | `0.0` | `find` and `apply`: seconds to pause between visited albums. |
| `--stop-after` | No | none | `find` and `apply`: stop after this many consecutive album failures. |
| `--restart` | No | off | `find` and `apply`: ignore prior ledger records and start fresh. |
| `--changed-list` | No | none | `apply` only: write the absolute paths of changed MP3s (tracks only, one per line); refused with `--dry-run`. |
| `--json` | No | off | Emit the mode report as structured JSON on stdout. |

A misplaced option is refused with exit `2`, naming the modes that take it.

## Modes

- **`scan`**: offline and read-only. Counts, for each art check, the albums that fail it
  with up to three example album names, and lists the albums `find` would search. Takes no
  lock and makes no `.tagsmith-art/` folder. An unreadable album is an error line and the
  scan goes on; an album reached through a link is named, counted, and not read.
- **`find`**: searches the sources for each album that needs a cover (none, or one under
  the minimum), in library order, in this process (`find` changes only an album's
  `.tagsmith-art/.proposal/`). One pacer lives for the whole sweep, so each host's interval
  (MusicBrainz's one request a second included) holds across albums, not per album. It
  prints one list of the albums left holding a proposal, from this run or an earlier one,
  with the source, size, and match kind of each, and names `tagsmith art --album <dir>` as
  the way to confirm one. Outcomes are recorded in the find ledger, so a second run skips
  albums already searched under the same rules; `--restart` searches them all again.
  Before each album it prints `[i/N] <album> · <elapsed> elapsed · about <left> left`
  (the estimate after the first few albums), `N` counting the albums this run has left.
  Rate-limit waits are part of each album's time, since the pacer's clock times the line
  too; every album searched counts toward the average, those found not to need a cover
  included, since they are spread through the library.
- **`apply`**: the tag sweep's apply loop (`sweep/sweep.md`) with `art.py --mode apply` as
  the child. It plans the picture-unchanged fixes in-process to skip albums with nothing
  to fix, then runs one child per remaining album. The command line never carries
  `--cover`, `--square`, `--shrink`, or `--crop`: each picture choice is named, per album.
  A skipped strip (no `jpegtran`, or a rotated JPEG) holds its album back: it is
  reported with the reason and not recorded as done in the ledger, so a later run, after
  `jpegtran` is installed, plans it again with no `--restart`. That holds when the album
  had other fixes too: its child runs them, and the visit is recorded `held_back`, not
  `ok`, so it is not counted done. Each album is planned once per visit. The sweep also
  prints a warning at the start when `jpegtran` is absent. Its progress line per album,
  `[611/1623] Artist/Album · 29m elapsed · about 48m left`, is the tag sweep's.
- **`accept`**: walks every non-linked album under `--library` under the art-sweep lock,
  archives each album's art run manifests under `$XDG_STATE_HOME/tagsmith-art/accepted/`,
  and removes `.tagsmith-art/` (discarding any pending `.proposal/` or `.previews/` inside
  it). `--dry-run` previews without deleting; `--json` emits the structured tally. Linked
  albums are skipped and reported; a per-album refusal or deletion error is tallied
  without aborting the sweep and exits `1`.

## Ledgers

State lives under `$XDG_STATE_HOME/tagsmith-art/sweep/`: the apply ledger
`ledger-<16hex>.jsonl` and the find ledger `ledger-<16hex>-find.jsonl`, each with a lock
beside it, so a find sweep and an apply sweep never share a record. The tag half's ledger
is in `tagsmith/sweep/`. A ledger line records the rules digest, so a changed `rules.toml`
voids it.

## Pacing

`find` builds one pacer for the whole sweep and wraps it around the fetch seam, so the
per-host intervals in `art/art.md` ("Sources") hold across albums: a second search
against MusicBrainz waits out what remains of its one second whatever album it is for.
`--pause-seconds` adds a pause between visited albums on top of that, and `--limit`
and `--stop-after` bound a run. Interrupting a pause stops the sweep cleanly (exit
`130`), and the album being searched is not recorded.

## Why the sweep never picks a picture

Choosing a cover is a judgment about how an album should look: which edition, a crop or
a split, a shrink. The sweep has no one to ask, and a wrong cover written across a
library is expensive to find. So `find` only collects proposals, `apply` only runs the
picture-unchanged fixes, and the command line carries no `--cover`, `--crop`,
`--square`, or `--shrink`. Each picture is chosen per album with `tagsmith art`.

## Failures

One album failing (unreadable, lock held, a bad proposal, a failed child) is reported and
the sweep continues. The report gives each album's outcome.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Done, nothing failed. |
| `1` | An album failed, or `--stop-after` halted the sweep. |
| `2` | The sweep cannot run: bad options or config, an unlistable library, or another sweep holds the lock. |
| `3` | A ledger line, the changed list, or the report could not be written. |
| `130` | Interrupted; the album being searched is not recorded. |

## Sample

`samples/README.md` builds two albums with the art tool's sample builder and sweeps them.
