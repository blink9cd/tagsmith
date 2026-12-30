# `tagsmith art` (`art.py`)

Checks, finds, and safely fixes one album's cover art, with undo. Runs alone as
`art.py` or through the dispatcher as `tagsmith art`. Only `find` uses the network;
`scan` and `apply` never do (an offline tripwire test proves it).

## Prerequisites

- Python >= 3.12 with mutagen and Pillow (see `pyproject.toml`).
- `jpegtran` (libjpeg-turbo 2.1 or later) for the lossless JPEG strip; see below.
- Optional `[art]` table in `rules.toml`, and `sources.toml` beside it (mode 600) for
  the source switches, the Discogs token, and a contact.

## Usage

```text
python art.py --album <folder> [--mode scan|find|apply|undo|prune|accept] [options]
```

## Modes

| Mode | What it does | What it touches |
| --- | --- | --- |
| `scan` | Reports what is wrong with the cover: no cover, under the minimum, not square, metadata, several images, tracks that differ, an oversized or missing sidecar. | Nothing. |
| `find` | Asks the sources in order (Apple, the Cover Art Archive, Discogs with your token, Deezer), measures the matches, and writes the best as a proposal. Searches only when the cover is missing or under the minimum, unless `--force`. | `.tagsmith-art/.proposal/` only. |
| `apply` | Backs up, then writes each track and the sidecar. With no cover option it runs only the picture-unchanged fixes `[art] fix` enables; `--cover`, `--square`, or `--shrink` name a picture change. `--dry-run` previews. | Tracks, the sidecar, `.tagsmith-art/` (the run, its backups, a consumed proposal). |
| `undo` | Restores every track and sidecar of the newest run (or `--run-id`) byte for byte. A track changed after the run is left alone and reported. | Tracks, the sidecar, the run's record. |
| `prune` | Removes run folders that are fully undone. | `.tagsmith-art/`. |
| `accept` | Archives each run's manifest and removes `.tagsmith-art/`, discarding a pending proposal. | `.tagsmith-art/`. |

## Options

| Option | Modes | Default |
| --- | --- | --- |
| `--album PATH` | all (required) | none |
| `--mode` | | `scan` |
| `--rules PATH` | scan, find, apply | `$XDG_CONFIG_HOME/tagsmith/rules.toml` |
| `--sources PATH` | find | `sources.toml` beside the rules |
| `--force` | find | off |
| `--cover candidate\|preview\|track:NAME\|common\|FILE` | apply | none |
| `--crop center\|split` | apply (needs `--cover` or `--square`) | none |
| `--square`, `--shrink` | apply | off |
| `--dry-run` | apply, prune, accept | off |
| `--run-id ID` | undo | newest run |
| `--pending` | undo | off |
| `--changed-list PATH` | apply, undo | none |
| `--progress-lines` | apply, undo | off |
| `--json` | all | off |

An option given to a mode that does not take it is refused with exit `2`, naming the
modes that do. `--changed-list` is refused with `--dry-run`, and holds track paths only.
`--pending` is refused with `--run-id`, and `--progress-lines` with `--json`.

`--pending` undoes the newest art run that still has something to revert (a track or a
sidecar not yet undone), rather than the newest run, so a second `undo --pending` moves
on to the older run. With every run undone it exits `2`, `no run to undo under
<album>`. The refusal while a peer half (`.tagsmith/`, `.tagsmith-identify/`, or
`.tagsmith-health/genres/`) holds a newer run is unchanged.

`--progress-lines` is for a program reading stdout through a pipe. `undo` prints
`backup: .tagsmith-art/<run id>/`, naming the run, once its record is read and before
the undo starts. `apply` first prints `Checking the cover` and `Preparing the cover` as
each stage begins, then the same `backup:` line for its new run before the first track
is written, then `track <n> of <total>` as each track is recorded, so a reader can
follow the run as it goes; a dry run, a refused plan, or a plan with nothing to change
makes no run, so none of them prints a `backup:` or track line, and a dry run no stage. In both modes the counts line gains
the undo state measured after the run: which half's run an undo can take next, as
`undo tags N` and `undo art N` (each `0` or `1`, at most one `1`, and both `0` when
`.tagsmith-health/genres/` holds the newest run), with `undo identify 1` appended only
when identify holds the newest pending run, as in
`changed 1 · unchanged 0 · errors 0 · undo tags 0 · undo art 1`. A refused plan
prints its counts line with the state too, so a reader always has a line to read, and
appends `previews 1` when it wrote crop previews to `.tagsmith-art/.previews/`.
Without the flag the report is unchanged. A state that cannot be read (a run folder
that cannot be listed) never changes the run's exit code: the counts line goes out
without the suffix, which a reader takes as no undo to offer, and one stderr line says
`<prog>: undo state unreadable: <error>`.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Done (`scan` and `find` exit `0` whatever they found). |
| `1` | A track, the sidecar, or the proposal move failed, or a run stopped short. |
| `2` | Cannot run: bad options or config, no tracks, a refused plan, a missing or bad proposal (run `find` again), `--cover common` with no shared cover (`no shared cover: no track carries a front cover`), the album lock held, a newer pending run in `.tagsmith/`, `.tagsmith-identify/`, or `.tagsmith-health/genres/`, no `jpegtran` for a strip `find` needs, or `find` with no album artist and album to ask with. |
| `3` | The work ran but its record, `--changed-list`, or report could not be written. |
| `130` | Interrupted. |

## The album lock and the run folders

An art run and a tag run share one album lock (`.tagsmith/lock`): neither waits, and
each refuses while the other holds it. `find` holds the lock only while it writes the
proposal, so a long search never blocks a tag run. Art runs live in `.tagsmith-art/`,
apart from the tag half's `.tagsmith/`, and an undo in either half refuses while the
other holds a newer run with something left to revert (a track, or an art run's
sidecar, not yet undone), naming it. Undo that newer run first, and the refused undo
then runs.

`.tagsmith-art/.proposal/` holds the pending proposal (`proposal.json` and its images);
`apply --cover candidate` moves it into its run. `.tagsmith-art/.previews/` holds the
two crop previews of a refused big mismatch (and `source.<ext>` for a chosen image file,
which `--cover preview --crop center|split` reads). A `find` killed mid-write can leave a
`.proposal.<hex>.build` folder: the next `find` removes it, and until then `accept`
refuses it by name, which is the safe direction.

### The cover before and after

Each run keeps small records of the cover for a reader such as the Dock window. They are
not backups: undo restores from none of them, and they go when `prune` or `accept`
removes the run. A run made by `tagsmith fix` leaves pictures behind even then: the fix's
own folder, `.tagsmith/fix/<run id>/`, holds the before and after pictures as hard links
to the run's own (copies where the file system has no hard links). The tag half clears
that folder: its `prune` once both halves' runs are gone, and its `accept` always
(`fix/fix.md`, "The record").

| File in `.tagsmith-art/<run id>/` | What it holds | Written |
| --- | --- | --- |
| `before.<ext>` | The embedded cover most tracks had, else a copy of the album's sidecar. Absent when the run backed up a sidecar (`sidecar/<name>` is that picture) or the album had no cover. | By `apply`, before the first track |
| `after.<ext>` | The cover the run applied. | By `apply`, before the first track |
| `before-undo.<ext>` | The run's cover, which the undo took away: the sidecar the run wrote if it is still there, else the cover most of the tracks still holding the run's bytes carry. | By `undo`, before the first track |
| `after-undo.<ext>` | The cover the undo put back, only when no saved picture already is that cover. | By `undo`, once it is whole |

`<ext>` is `.jpg` or `.png` by the picture's own signature, and `.bin` for anything
else a track carried. The run's `manifest.json` names them:

- `media` and `undo_media` are each `{"before": ..., "after": ...}`, with a path inside
  the run folder or `null` for no cover. A missing key means nothing was recorded: a run
  made before these existed, one that changed nothing, an undo not yet whole, or an undo
  whose covers cannot be proved.
- `tracks[].after.changes` words each track's changes in plain English
  (`cover metadata stripped`), beside the terse `consistency_changes`.
- `notes` says what a run did when it changed the sidecar and no track:
  `Created folder.jpg` or `Updated folder.jpg`.

`apply` stops with the album untouched (exit `3`) when it cannot save a picture. `undo`
restores the album anyway, and its report says `cover pictures not saved: <error>`. An
undo that left a track or sidecar pending keeps its first `before-undo` picture and
records `undo_media` once a later undo finishes the job.

`undo_media` says what the undo took away and what it put back, never a guess. The cover
put back is the album's cover before the run when the undo changed a sidecar, else the
one most of the tracks it restored carry. When none of those tracks carries a cover, it
is the album's cover before the run again, such as a sidecar the run left alone. An undo
that leaves the front cover as it was, since the run only dropped an extra picture,
records the same cover on both sides. The key stays missing when:

- the undo changed no byte of the album (every track had failed, say), or found no cover
  of the run's to take away;
- the tracks it restored carry no cover, and the run is one from before `media` existed
  that backed up no sidecar, so the album's cover before it is not known;
- an earlier undo did part of the job without keeping its picture, and nothing left to
  undo still holds the run's cover;
- an earlier undo kept its picture and finished with a sidecar, but the tracks' old cover
  differs from the album's cover before the run, so which one it put back is not known.

## Sources

`find` asks every enabled source, in this order (Apple, the Cover Art Archive, Discogs,
Deezer), and ranks all the matches together. What leaves your machine is the album
artist and album title: no file name, no path, and no other tag. The year and track
count are used only on your machine, to tell editions apart. Every request carries the
generic User-Agent `tagsmith/<version>`. A `contact` you set in `sources.toml` is
appended to it in parentheses only on requests to `musicbrainz.org` and
`coverartarchive.org`, which ask for one; Apple, Discogs, Deezer, and every image host
never see it. Pacing is per host (`HOST_INTERVALS` in `ta_pace.py`), and one pacer lives
for a whole run, so an `art-sweep` keeps each host's interval across albums.

The terms below were read on 2026-12-14 and paraphrased. They change; the page is
the authority, and the person running the tool is the one bound by them.

| Source | Interval kept | Sent | Token | What its terms say about the image |
| --- | --- | --- | --- | --- |
| Apple (iTunes Search API) | 3 s per host (20 a minute, its stated ceiling) | Artist and album | None | Promotional use only |
| Cover Art Archive and MusicBrainz | 1 s per host | Artist and album | None | See below |
| Discogs | 1 s per host | Artist and album | Your own, in the `Authorization` header | See below |
| Deezer | 0.2 s per host | Artist and album | None | Do not store |

### Apple

Page: `https://performance-partners.apple.com/search-api` (read 2026-12-14). It limits
the Search API to about 20 calls a minute, subject to change, which is why `find` waits
3 seconds between calls to `itunes.apple.com`. It lets developers use album art from
the API only to promote store content, not for entertainment. A cover you embed in your
own library is outside that, so treat Apple's cover as a convenience and keep to
your own judgment about it. The Apple Media Services marketing guidelines page
(`https://www.apple.com/itunes/marketing-on-music/`) answered 404 on 2026-12-14 and
could not be read; nothing here is written from memory of it.

### The Cover Art Archive and MusicBrainz

Pages: `https://musicbrainz.org/doc/MusicBrainz_API/Rate_Limiting` and
`https://musicbrainz.org/doc/Cover_Art_Archive/API` (read 2026-12-14). MusicBrainz asks
for at most one request a second from an address and answers 503 beyond it, so
`find` waits 1 second between calls to `musicbrainz.org` and to `coverartarchive.org`
(the latter states no rate limit of its own). It asks for a descriptive User-Agent that
lets its operators reach the author, in the form `name/version ( contact )`.
**Set `contact` in `sources.toml`** (an address or a URL of yours): a client without
one looks anonymous to MusicBrainz and gets throttled, which shows up as a missing
Cover Art Archive candidate on some albums. The images are hosted by the Internet
Archive; its terms page answered on 2026-12-14, but this tool did not confirm what it
says about reuse, so check `https://archive.org/about/terms.php` before reusing a
cover beyond your own library.

### Discogs

Pages: `https://www.discogs.com/developers` and its API terms of use. Both answered
403 to a plain request on 2026-12-14 and could not be read, so nothing is claimed here
about the terms themselves. When this tool was tested on 2026-12-14, Discogs answered
every search sent without a token with HTTP 401, so the tool asks Discogs only when you
give it your own personal access token, **set only in `sources.toml`**
(`[discogs] token`).
The token travels only in the `Authorization` header to `api.discogs.com`; it is never
printed, logged, put in a command line, or written into a run folder. `sources.toml`
must be readable by you only (mode 600 on POSIX); the tool refuses it otherwise. Read Discogs's
terms yourself before using its images; the 1-second interval is the tool's own
conservative choice, not a limit read from a page.

### Deezer

Pages: `https://developers.deezer.com/termsofuse` and
`https://developers.deezer.com/guidelines` (read 2026-12-14). **Deezer's terms forbid
storing its content: they bar making a local copy of anything the service makes
available, or a separate database of it.** The tool does not stop you. A Deezer cover
is proposed like any other, ranked on size and match, and it is kept only as the
proposal you asked `find` for (under `.tagsmith-art/.proposal/`) and embedded only
when you run `apply --cover candidate`. If you accept Deezer's terms as binding on you,
turn it off with `enabled = false` under `[deezer]` in `sources.toml`. The 0.2-second
interval is the tool's own choice; the pages state no rate figure that was relied on.

### `sources.toml`

```toml
contact = "<your address or URL>"   # optional; sent to MusicBrainz and CAA only
[apple]
enabled = true
[cover_art_archive]
enabled = true
[discogs]
enabled = true
token = "<your Discogs token>"      # Discogs is asked only with one
[deezer]
enabled = true
```

It sits beside `rules.toml` (`--sources` names another path). When the default file is
absent, every source is on with no contact and no Discogs; a `--sources` path that does
not exist is refused.

## Behaviors worth knowing

- **Undo leaves a changed track alone.** `apply` records each written track's SHA-256
  after the write. `undo` restores a track only when its current hash matches the recorded
  before or after hash; a track edited since (by Music or a tagger) is skipped and
  reported as an error, and its entry stays pending.
- **A rotated JPEG is not stripped.** A lossless strip of a JPEG whose EXIF
  orientation is not 1 is refused (the rotation would be lost), so that cover is
  reported as skipped and left untouched. Squaring, shrinking, and re-encoding apply
  the orientation first.
- **An unusable sidecar is reported, never overwritten.** A sidecar that is a link,
  unreadable, or oversized is a finding of its own, on an album with or without a
  cover, and `apply` refuses to write over that name.
- **Without `jpegtran`, JPEG strips are skipped**, reported per picture with the
  reason, and the album carries on. `art-sweep --mode apply` holds such an album back:
  it is not recorded as done, so a later run, after installing `jpegtran`, retries it.
- **Previews go to `.previews/`.** A refused `--square` or `--cover FILE` (a big
  mismatch) writes both crop previews there, beside `.proposal/`, never over a pending
  proposal. For `--cover FILE`, a copy of the source image is also saved as
  `source.<ext>` so `--cover preview --crop center|split` can apply it without re-picking
  the file. An `apply` that then succeeds removes them (including `source.<ext>`), since
  they are spent; a folder of yours inside `.previews/` is left alone. A refused `apply`
  keeps them.
- **A sidecar that matched the cover follows it.** When `apply` strips the embedded
  cover's metadata and the album's one sidecar held the same bytes, the sidecar is
  rewritten with the stripped bytes under its own name, backed up and undone like any
  sidecar write, so `apply` never leaves the "sidecar differs" finding behind. A
  sidecar that already differed, or one of several, is left for you. A named cover
  (`--cover`, `--square`, `--shrink`) always writes the sidecar with the new cover.
- **`--cover common` puts the shared cover on every track.** It names the cover most
  tracks carry (the earliest track's on a tie), the one `scan` measures, and writes it
  to every track and the sidecar as a named cover, so a bare track or one with another
  cover gets it, backed up, recorded, and undone like any named cover. It is already
  the album's cover, so a shape that is not square is kept rather than refused;
  `--square`, `--shrink`, and `--crop` rework it as they would any named cover. Its
  metadata is stripped as for any named cover. With no front cover on any track it
  exits `2`.
- **A lone picture typed Other counts as the cover.** Many taggers write the cover with
  ID3 picture type 0 (Other). A track whose only picture is typed Other is checked as
  if it were the front cover (metadata, size, square) and is not sent to `find`.
- **An undo cut short leaves the sidecar for the retry.** When the track undo is
  interrupted or its record cannot be written, the sidecars are not touched, so a
  rerun of `undo` finishes both.
- **A cover file named in another letter case is still yours.** macOS and Windows folders
  usually ignore letter case, so on an album holding `Folder.jpg`, the `folder.jpg` a run
  planned but never wrote opens your own file. `undo` checks the name as the folder spells
  it and the bytes, leaves your file untouched, and finishes. A `Folder.jpg` edited since
  the run is still left alone and reported.

## Lossless strip and `jpegtran`

A JPEG strip runs `jpegtran -copy icc`, which needs libjpeg-turbo 2.1 or later (the
`jpeg-turbo` package the `jpegtran` prerequisite installs). An older `jpegtran` rejects
`-copy icc`; the strip reports that as a refused strip, never a silent one. A missing
`jpegtran` is a different, documented condition (`StripUnavailableError`), so a caller
can report the strip as skipped. Every strip is confirmed before it is accepted: the
pixels decode identically, the ICC profile is byte for byte the same, and no metadata
is left.
