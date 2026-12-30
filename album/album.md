# `tagsmith album` (`album.py`)

Per-album CLI for inspecting, normalizing, backing up, undoing, pruning, and accepting
MP3 ID3 tag edits: non-standard fields and untypable characters, plus album
consistency checks, ID3v2.4 standardization, and opt-in track renames.

## Prerequisites

- Python >= 3.12 with `mutagen` installed (see `pyproject.toml`).
- Optional rules file at `$XDG_CONFIG_HOME/tagsmith/rules.toml` (falling back to
  `~/.config/tagsmith/rules.toml`), or pass `--rules <path>`. When no rules file exists
  at the default path, `tagsmith` runs with built-in safe defaults (no field removals and
  report-only character checks).

## Usage

```text
python album.py --album <dir> [--mode {scan,apply,undo,prune,accept}]
                [--rules <path>] [--dry-run] [--run-id <id>] [--pending]
                [--track <mp3>] [--changed-list <path>] [--progress-lines]
                [--json]
```

## Options

| Option | Required | Default | Description |
| --- | --- | --- | --- |
| `--album` | Yes | - | Album folder to inspect or modify; every MP3 under it is a track. |
| `--mode` | No | `scan` | Operation mode: `scan`, `apply`, `undo`, `prune`, or `accept`. |
| `--rules` | No | XDG default | `scan` and `apply` only: path to `rules.toml`. |
| `--dry-run` | No | off | `apply`, `prune`, and `accept` only: preview without modifying disk. |
| `--run-id` | No | newest | `undo` only: run ID inside `.tagsmith/` to restore. |
| `--pending` | No | off | `undo` only: undo the newest run that is not fully undone; refused with `--run-id`. |
| `--track` | No | all tracks | `scan`, `apply`, and `undo` only: single MP3 under `--album` (`undo` also takes a renamed track's original name). |
| `--changed-list` | No | none | `apply` and `undo` only: write the absolute final paths of modified MP3s (renamed names included; one per line) for downstream library tools; refused with `--dry-run`. |
| `--progress-lines` | No | off | `apply` and `undo` only: lines for a program reading stdout through a pipe (see `undo` below); refused with `--json`. |
| `--json` | No | off | Emit the mode report as structured JSON on stdout. |
| `--help` | No | - | Show CLI usage, auto-derived defaults, and prerequisites. |

## Modes

- **`scan`**: Read-only inspection of non-standard ID3 fields, untypable characters,
  and the consistency checks below. The text report lists each track's consistency
  findings and planned rename, then the album notices; `--json` carries them as each
  track's `consistency_findings` and `rename_to`, plus a top-level `notices` list.
  Never takes a lock or creates `.tagsmith/`.
- **`apply`**: Acquires the album lock, snapshots raw ID3v2 head and APEv2/ID3v1 tail
  bytes under `.tagsmith/<run-id>/tags/`, applies planned removals, character folds,
  and consistency fixes atomically after verifying `audio_sha256` is unchanged, renames
  a track when the rules opt in, records each track's outcome (any `renamed_to`, and
  `changes`, each change in plain English, worded by `tagsmith_project`'s `ts_changes`) in
  the run's `manifest.json` and each written track's new SHA-256 in its
  `track-hashes.json` (before the replace; see "Undo leaves a later edit alone"), and
  prints `backup: .tagsmith/<run-id>/` on stdout before the first track, then
  `track <n> of <total>` as each track is recorded (text mode, not on a dry run). The
  report lists each consistency change, the findings left as report-only,
  and the album notices; `--json` adds `consistency_changes`, `consistency_findings`,
  and `renamed_to` to each track, plus `notices`. With `--progress-lines` the output is
  the same, and the counts line gains the undo state measured after the run, as `undo`
  below describes: `changed 2 · unchanged 0 · errors 0 · undo tags 1 · undo art 0`.
  A state that cannot be read (a run folder that cannot be listed) never changes the
  exit code of an apply or undo: the counts line goes out without the suffix, which a
  reader takes as no undo to offer, and one stderr line says
  `<prog>: undo state unreadable: <error>`.
- **`undo`**: Verifies current `audio_sha256` matches the backup manifest (refusing if
  audio changed out-of-band), splices `[saved head] + [current audio] + [saved tail]`,
  verifies the restored file matches `file_sha256_before`, and atomically replaces the
  MP3 byte-for-byte. A renamed track is restored under its new name and then moved back
  to its original one. A note in the report (and `note` in `--json`) names any file undo
  left in place beside a restored track. A track edited since the run is left alone
  (see "Undo leaves a later edit alone").
  - `--pending` takes the newest run that still has a track to revert, rather than the
    newest run, so a second `undo --pending` moves on to the older run. With every run
    undone it exits `2`, `no run to undo under <album>`. The refusal while a peer half
    (`.tagsmith-art/`, `.tagsmith-identify/`, or `.tagsmith-health/genres/`) holds a
    newer run is unchanged.
  - `--progress-lines` prints `backup: .tagsmith/<run id>/`, naming the run, before
    the undo starts, and the counts line gains the undo state measured after it: which
    half's run an undo can take next, as `undo tags N` and `undo art N` (each `0` or `1`,
    at most one `1`, and both `0` when `.tagsmith-health/genres/` holds the newest run),
    with `undo identify 1` appended only when identify holds the newest pending run, as in
    `undone 3 · unchanged 0 · already undone 0 · errors 0 · undo tags 1 · undo art 0`.
    The record line waits until the run's manifest is read, so a run that cannot be
    read is never named. Without the flag the report is unchanged.
- **`prune`**: Removes undone runs, unfinished backups (no manifest), and leftover
  `.pruning` directories while keeping active runs and the newest readable run when
  another active run exists. It then removes each `tagsmith fix` record in
  `.tagsmith/fix/` whose tag and art runs are all gone, listed as `fix/<run id>`; a record
  that names no run, cannot be read, or whose fix is still running is kept.
- **`accept`**: Refuses if unfinished runs or unknown entries exist inside `.tagsmith/`,
  or while a `tagsmith fix` of the album is running; otherwise archives each run's
  `manifest.json` verbatim under `$XDG_STATE_HOME/tagsmith/accepted/<utc>-<16hex>/` and
  removes `.tagsmith/`, the fix records included. Those are not archived, and an unknown
  entry among them refuses the accept too (`fix/fix.md`, "The record").

## Hard-Protected Frames

`[fields]` rules never remove a hard-protected frame: a rule that names one is a
configuration error, and a broad glob such as `TXXX:*` still loads but passes over every
protected frame it matches. The set is the core frames in `ts_fields.PROTECTED_FRAMES`
(titles, artists, album, numbering, dates, genre, compilation, sort fields, lyrics, and
cover art) plus the gain frames, matched in any letter case: `TXXX:MP3GAIN_*`,
`TXXX:REPLAYGAIN_*`, and the APEv2 `MP3GAIN_*` and `REPLAYGAIN_*` items. Gain values
are measured from the audio and costly to regenerate, whichever tool wrote them
(MP3Gain, foobar2000, rsgain, beets), so the character checks skip them too.

## Consistency Checks

`rules.toml` takes two optional tables for consistency checks. `[consistency]` sets each
of the twelve checks to `fix`, `report`, or `ignore`: `whitespace`, `featuring`,
`artist_album_artist`, `track_numbers`, `disc_numbers`, `numbering`,
`one_album_one_value`, `compilation`, `sort_fields`, `filenames`, `tag_versions`, and
`capitalization`. `[capitalization]` takes `exceptions`, a list of values the title-case
check leaves exactly as written. The loader also accepts optional `[art]`, `[health]`,
and `[genres]` tables for the art and health subcommands without changing the album tag
digest.

- **Configs without `[consistency]` stay report-only.** A rules file without `[consistency]` reports
  every check and writes nothing new, so an existing config never starts changing
  tracks unasked.
- **Defaults once the table is present.** A check the table leaves out fixes, except
  `numbering`, `one_album_one_value`, `filenames`, and `capitalization`, which report.
  `numbering` and `one_album_one_value` never guess a fix: setting either to `fix` is a
  configuration error.
- **Renames are opt-in.** `rename_tracks = true` renames tracks in place to
  `NN - Artist - Title.mp3` and turns `filenames` to `fix` (it refuses
  `filenames = "ignore"`). A rename that would collide with another file is refused and
  reported, never forced.
- **Folder notices are report-only.** An album folder name that disagrees with `TALB`,
  or an album or artist folder name holding untypable characters, is listed under the
  album notices; folders are never moved or renamed.
- **Names are always typable by default.** Track names and the expected album folder
  name are built from fully folded text (curly quotes, dashes, ellipses, accents and the
  rest), whatever the `[characters]` actions say: those actions govern tag values only.
  A value in `keep_values` stays unfolded, and "filename keeps untypable characters" is
  noticed only for a character with no typable fold. Setting `fold_typable = false`
  under `[naming]` skips untypable-character folding and notices on filenames and folder
  names while still stripping illegal filesystem characters (`/\:|*?"<>`). The album
  folder notice quotes both names, as in
  `album folder "<folder>" differs from TALB; expected "<name>"`.
- **Configurable `[naming]` table.** An optional `[naming]` table customizes
  `track_filename` (default `"{track:02d} - {artist} - {title}.mp3"`, which preserves
  dynamic 3-digit track padding on 100+ track albums), `album_folder` (default
  `"{album}"`), `artist_folder` (default `"{artist}"`), `disc_folder` (default
  `"Disc {disc}"`), `compilation_artist` (default `"Various Artists"`, matched
  case-insensitively), and `fold_typable` (default `true`). Each template allows only
  its own plain placeholders (no attribute or index traversal): `track_filename`
  allows `{artist}`, `{album_artist}`, `{album}`, `{title}`, `{track}`, `{disc}`,
  `{disc_total}`, and `{year}`; `album_folder` allows `{album}`, `{artist}`,
  `{album_artist}`, and `{year}`; `artist_folder` allows `{artist}` and
  `{album_artist}`; and `disc_folder` allows `{disc}` and `{disc_total}`. Templates
  reject unsupported placeholders, path separators (`/`, `\`), and `..`, and require
  `track_filename` to end with `.mp3`. Omitting `[naming]` (or setting all defaults)
  preserves the existing rules digest.
- **`tag_versions = "fix"`** upgrades the tag to ID3v2.4, consolidates `TYER`/`TDAT`
  into `TDRC` and duplicate genres into one `TCON`, strips an ID3v1 tail, and keeps
  only the `MP3GAIN_*` and `REPLAYGAIN_*` items of an APEv2 tail (MP3Gain writes its
  ReplayGain values there, often as their only copy). A `TIME` frame, and any `TYER` or
  `TDAT` that cannot be consolidated, stays in the ID3v2.4 tag rather than being
  guessed at.
- **`disc_numbers = "ignore"`** on a multi-disc album means a track with no usable disc
  number produces no finding at all (under `report` or `fix` it is reported, never
  assigned a disc).
- **`sort_fields = "fix"` fixes only near-copies.** A sort frame (`TSOA`, `TSOP`,
  `TSO2`, `TSOT`) is rewritten only when it matches its display frame, or one of the
  accepted inversions ("Strokes, The" and, for the artist frames, "Smith, John"),
  apart from letter case and spacing. Any other difference is reported and never
  written, because a sort value may deliberately differ from its display: a Latin
  reading of a name in another script, or "Who, The - Live at Leeds".
- **Names compare in Unicode NFC.** A filename that an NFD filesystem hands back
  decomposed still matches tags holding the same name composed, so it is never
  flagged or renamed again; rename collisions compare NFC forms the same way.
- **Inspection never hashes audio.** `scan`, the sweep scan, and the pre-scan read
  only each track's tags; the audio is hashed only when a track is backed up,
  written, verified, or undone.
- **Whole-album judgment.** `--track` still inspects every track, because the album
  checks (totals, gaps, shared values) judge the tracks they are given; only the selected
  track is written. A `--track` run exits `2` when any other track in the album cannot
  be read.

### Undoing a renamed track

Undo finds each track itself: under its recorded new name, or back at its original
name. Only for a track whose apply was interrupted after the move but before it was
recorded does undo scan the track's folder for the one MP3 holding its backed-up
audio; a track recorded as done whose file has gone is reported missing, so an
unrelated file with the same audio is never taken. When more than one file could be
the track (another track of the run shares its audio, as two silent filler tracks do,
or several unclaimed files hold it), undo refuses that track rather than guessing, and
names every candidate file so it can be put back by hand. `--track` names a track by
its original name or its current one; a name that answers to two tracks of the run is
refused.

### Undo leaves a later edit alone

Undo restores a track's whole tag section from its backup, so restoring a track the
owner retagged after the run (in Music.app or Picard, say) would silently erase that
edit. So `apply` hashes each track's new bytes, from the confirmed temporary file,
into the run's `track-hashes.json` just before the atomic replace; the record is
started, empty, before the first write. A track killed before its replace still holds
its before bytes and one killed after it holds its recorded after bytes, and undo
restores either. A hash that cannot be recorded stops the run as a record error, the
track untouched. Undo hashes each track where it is now (under its new name, for a
renamed track) and leaves one matching neither hash alone: that track's error is
`<track>: changed since the run; left alone`, it stays pending, and the other tracks
restore. Reverting the edit and undoing again finishes it. A track whose audio changed
is not held this way: undo refuses it as `audio payload changed since backup`, naming
the real cause.

A run made before this check has no `track-hashes.json`; it undoes exactly as it
always did, and the report says `this run predates the changed-since check` (`--json`:
`"predates_check": true`). A record that exists but cannot be read, or has an unknown
schema, holds every written track, as does a record missing one track's hash: never
overwriting is the safe direction. The art half shares this record and its check
(`src/ts_hashes.py`).

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | Success (all tracks processed with no errors). |
| `1` | One or more tracks errored (or a folder removal errored). |
| `2` | Could not run (invalid options, missing album, lock held, accept refused, etc.). |
| `3` | Run work began, but the manifest, `--changed-list`, or stdout/stderr report could not be written. |
| `130` | Interrupted by `Ctrl-C` (`SIGINT`). |
