# `tagsmith fix` (`fix.py`)

One album, both halves, one run: the tag fixes, then the picture-unchanged art fixes,
then a cover search when the cover is missing or too small, then a big mismatch's two crop
previews. It is the one action the Dock app runs for each dropped album, and it writes a
record of its own that ties the two halves' runs together, so a reader can follow the
run's tracks as it goes and find each half's run to undo.

It calls each half's own functions in this process, not a subprocess, so the options,
reports, and errors are the halves' own (`album/album.md`, `art/art.md`).

## Prerequisites

- Python >= 3.12 with `mutagen` and `Pillow` installed (see `pyproject.toml`).
- `jpegtran` (libjpeg-turbo 2.1 or later) for the art half's lossless JPEG strip
  (e.g. `brew install jpeg-turbo`, `apt install libjpeg-turbo-progs`, or
  `dnf install libjpeg-turbo-utils`). Without it the strip is
  reported as skipped and the run carries on.
- An optional `rules.toml`, read by both halves (its `[art]` table by the art half), and
  `sources.toml` beside it (mode 600) for find's sources (`art/art.md` describes both).
  Only the find step uses the network.

## Usage

```text
python fix.py --album <dir> [--rules <path>] [--sources <path>]
              [--changed-list <path>] [--progress-lines] [--json]
```

## Options

| Option | Required | Default | Description |
| --- | --- | --- | --- |
| `--album` | Yes | - | Album folder to fix; every MP3 under it is a track. |
| `--rules` | No | XDG default | Path to `rules.toml`, read by both halves; built-in safe defaults when there is none. |
| `--sources` | No | beside `--rules`, else XDG default | Path to `sources.toml` (mode 600) for find; every keyless source is on when there is none. |
| `--changed-list` | No | off | Write the absolute final paths of modified MP3s from either half (renamed names included; one per line) for optional downstream library tools. |
| `--progress-lines` | No | off | For a program reading stdout through a pipe: the record line, each half's track counts, and find's line before the report. Refused with `--json`. |
| `--json` | No | off | Emit the report as structured JSON on stdout. |

## Steps

Each step takes and releases the album's one lock (`.tagsmith/lock`, shared by both
halves) itself, as the halves do on the command line, so no step waits on another. Fix
takes the lock only to create its record, before the first step: a held lock refuses the
whole run with exit `2` and the lock's own message, and leaves no record.

1. **Tags:** `album --mode apply` with the rules file.
2. **Art:** `art --mode apply` with no cover option: the picture-unchanged fixes only
   (metadata strip, the `folder.jpg` sidecar).
3. **Find:** `art --mode find`, only when a fresh scan after step 2 says the cover is
   missing or under the minimum. Find's own outcome is kept: `proposed`,
   `nothing_found`, `no_query`, or `not_needed` when the step was not needed.
4. **Square previews:** when the cover is not square and the mismatch is big, the
   square plan with no crop, which is refused with both crop previews in
   `.tagsmith-art/.previews/`. It plans under the lock and writes only the previews,
   never a track or a sidecar, so it changes nothing however the album changed since
   the scan.

A step that fails is recorded and the later steps still run, except that a failed tag
apply (a track error, a lost manifest, an interrupt, or a step that raised) stops the run
before art is touched: the album is then not in the state the art half expects.

Run ids have one-second resolution. When the tag step made a run, the art step waits
until the second that run started in has passed (under a second on a true clock), so the
art run's id orders after the tag run's and both ids stay true start times. The undo
state and the peer check every undo makes then agree that the art run is the newer, and
Undo art comes first. The wait is bounded at 1.5 seconds on the monotonic clock: a
clock that is frozen or stepped back fails the art step with one line saying so, the
tag fixes stay done, and the fix exits `1`.

A step error is the tool's own message (the lock's, for one). A step that fails, or a
Ctrl-C, after its half made a run still leaves the record naming that run: fix saves the
record one last time whatever stops the steps, filling in any run made during the fix.
A lookup of those runs that fails never replaces the report or a Ctrl-C: it is kept as
the record error (exit `3`, as the record may lack a run).

## The record

Every fix writes `.tagsmith/fix/<run id>/record.json` (the run-id form the halves use,
with a `-2` suffix for a second fix in the same second), created before the first step
and rewritten atomically after each. A step that made a run is saved twice: its run and
verdicts first, then what the run did, so a kill while the pictures are copied still
leaves the run named:

```json
{
  "schema": 1,
  "tags_run": "20261215T101500Z",
  "art_run": null,
  "find": "proposed",
  "square": "big mismatch",
  "notes": [],
  "step_errors": [],
  "off_square_text": "25%",
  "media": null,
  "tracks": [
    {
      "path": "01 - Song.mp3",
      "tags": "changed",
      "art": "unchanged",
      "outcome": "changed",
      "changes": ["Title: \"song\" → \"Song\""]
    }
  ]
}
```

- `tags_run` and `art_run` name the runs the steps made (`.tagsmith/<id>/` and
  `.tagsmith-art/<id>/`), `null` when a step changed nothing.
- `find` is `not reached` until step 3 is decided, then find's outcome, `not_needed`, or
  `error` when the step failed.
- `square` is `not reached` until step 4 is decided, then `small mismatch`,
  `big mismatch` (its previews written), `error`, or `null` for a square cover or none.
- Each track's `tags` and `art` are the verdict words the halves' reports print
  (`changed`, `unchanged`, `error`), or `not reached`. An art change that only took the
  cover's metadata reads `metadata removed`, since the picture is the same; `outcome` is the more notable of
  the two: an error over a change over unchanged over not reached. A track the tag half
  renamed is listed by its new name.
- Each track's `changes` are the lines both halves' manifests hold for it in plain
  English, tag changes first, and empty until its half's step is done. They are no
  verdict: a track whose rename was refused is `unchanged` and still has a line saying so.
- Each track's optional `error` holds the error text when a half failed on that track
  (omitted when there was no error; joined as `tags: <tag error>; art: <art error>` when
  both halves failed on the same track).
- `notes` are the changes that touch no one track, such as `Created folder.jpg` when the
  art step wrote only the sidecar.
- `step_errors` lists any whole-step failure (`tags`, `art`, `scan`, `find`, or `square`)
  as `<step>: <message>`, empty when every step ran cleanly.
- `off_square_text` is how far the cover is from square in the scan after step 2, as
  `1%` or `<1%`; `null` until that scan, for a square cover or none, and when the scan
  fails.
- `media` names the cover before and after the art run, as files beside `record.json`:
  `before.<ext>` and `after.<ext>`, with the extension the art run gave each. It is
  `null` until the art step is done, and when that run recorded no pictures; a side that
  is `null` inside the pair had no cover. When every pixel of the two is the same, both sides
  name the after picture, so a reader can show it once as unchanged.

A later save that fails, or does not read back as written, never stops the steps. The
error is kept as the record error (exit `3`), except when only the first of a run's two
saves fails, since the second holds all of it.

The pictures are hard links to the art run's own files, or copies where the file system
has no hard links. A picture reached through a link, or outside the art run's folder, is
refused. The album has already changed when these four are read, so a run that cannot be
read never changes the exit code: `changes` and `notes` go out without that run's lines,
`media` is `null` when either picture cannot be taken (never half a pair, which would say
there was no cover), and one stderr line says
`<prog>: the record lacks details of <run folder>: <error>`. A manifest from before these
fields existed simply has none.

The record holds no backup: undo reads none of it, the pictures included. The `fix`
folder is no run id, so undo and the peer check never see it. The tag half clears it:

- **`album --mode accept`** discards the whole `fix` folder with `.tagsmith/`, archiving
  none of it, since the runs' own manifests hold the same changes. Every entry directly in
  `fix` must be a real folder named like a run; a stray file, another name, or a link
  refuses the accept, which then removes nothing. What a record holds is not judged, so a
  damaged one never blocks accept, and a link inside one goes without its target.
- **`album --mode prune`** removes a record once every run it names is gone from both
  halves. One that names no run, or cannot be read, is kept. The art half's `prune` and
  `accept` never touch a record, so run them first: the tag half's `prune` then sees their
  runs as gone. A prune stopped part-way can leave `fix/<run id>.pruning`, which `accept`
  refuses until the tag half's `prune` runs again and finishes it.

The art half needs no record, so an art run not yet accepted still undoes after either.
Where the pictures are hard links, the disk space they share with the art run's own is
freed only when both names are gone. Without its record, the Dock app's Fix album row
shows neither the run's details nor its pictures.

While a fix runs, it holds `running.lock` in its record's folder. The album lock alone
would not do, since fix frees that between its steps: an accept landing there would delete
the tag run just made. While that lock is held, `accept` refuses
(`fix/<run id>: a fix of this album is still running`) and `prune` keeps the record. The
system frees a killed fix's lock, and the file itself stays, unheld, until the record goes.

## Output

Without `--progress-lines` the command prints its report alone: a table of each track's
two verdicts and outcome, the record folder, the runs made, find's outcome (and the
proposal folder when it proposed), the square word (and the previews when written), any
step error, and the counts line. The counts line names, in this order:

```text
tags changed 3 · art changed 1 · errors 0 · shrink 0 · square 0 · square big 1 · proposed 0 · proposed big 0 · no cover found 0 · shared 0 · shared small 0 · shared small unfound 0 · coverless 0 · small unfound 0 · undo tags 0 · undo art 1
```

| Field | Is |
| --- | --- |
| `tags changed` | Tracks the tag half changed. |
| `art changed` | Tracks the art half changed, and 1 more when it wrote the sidecar. |
| `errors` | Both halves' track and run-level errors, and every failed step. |
| `shrink` | `1` when the cover is over the size limit after step 2. |
| `square`, `square big` | `1` for a small mismatch, or a big one with its previews written. |
| `proposed`, `proposed big` | `1` when find proposed one picture, or a big mismatch's two. |
| `no cover found` | `1` when no track carries a front cover, and find found nothing or had no artist and album to ask. A cover that is only too small counts through `shared small unfound` or `small unfound` instead, so one problem counts once. |
| `shared` | `1` when, in the scan after step 2, the tracks do not all carry one front cover (some carry no picture, or they differ) and the cover most of them share is readable and not under the minimum. |
| `shared small` | As `shared`, but the shared cover is under the minimum and find proposed a cover. |
| `shared small unfound` | As `shared`, but the shared cover is under the minimum and find found none, or the find step failed. |
| `coverless` | `1` when no track carries a front cover (every track unreadable included), or the cover most tracks share is one no image reader accepts, even when every track agrees on it. When the scan after the art step fails, all four shared-cover fields (`shared`, `shared small`, `shared small unfound`, and `coverless`) are `0`, since the failure already counts in `errors`, which asks for a look. |
| `small unfound` | `1` when, in the scan after step 2, the readable tracks all carry the same front cover, it is under the minimum, and find found none, or the find step failed. Never `1` with `shared small unfound`; `0` when that scan fails. |
| `undo tags`, `undo art`, `undo identify` | The undo state after the run: which half an undo takes next, as `undo tags N` and `undo art N` (each `0` or `1`, at most one `1`, and both `0` when `.tagsmith-health/genres/` holds the newest run), with `undo identify 1` appended only when identify holds the newest pending run. |

A state that cannot be read never changes the exit code: the counts line goes out
without the undo fields, which a reader takes as no undo to offer, and one stderr line
says `<prog>: undo state unreadable: <error>`.

With `--progress-lines`, stdout carries, in order: `record: .tagsmith/fix/<run id>/`
before the first step; each half's own `backup:` line, unchanged; `tags: track <n> of
<total>` and `art: track <n> of <total>` per finished track; `Checking the cover` and
`Preparing the cover` before the art half's first track, and `Finding a cover` before
find; then the report, ending with the counts line, whose last field is
then `result <words>`: what changed and what is left, as the Dock app's row reads it. The
report names its record folder as `fix record:`, so only the first line starts `record:`.

`--json` prints the record, the counts by field name (undo state included), the
previews written, the step errors, and any record error.

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Every step done with no error (find finding nothing is not an error). |
| `1` | A track or a step failed. |
| `2` | Cannot run: the lock held, no album, no tracks, a bad option, a bad rules or sources file, a linked run folder, or a fix record whose first write failed. No track or cover is written; that failed first write can leave a `.tagsmith/fix/<run id>/` folder behind. |
| `3` | The fix record, a half's manifest, or the `--changed-list` file could not be written, the runs this fix made could not be listed, or the report could not be written. |
| `130` | Interrupted; the record and each half's manifest keep what finished. |

## Samples

See `samples/README.md` for a hand-verification run on the sample album.
