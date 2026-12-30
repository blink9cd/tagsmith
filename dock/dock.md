# dock

Run `tagsmith fix` on album folders from Finder and the Dock. `dock/dock.py` installs two
front doors to one queue: a Finder Quick Action titled **Tagsmith: Fix album**, and a Dock
app named **Tagsmith**. Selecting one or more folders and choosing the Quick Action, or
dropping them on the Dock icon, queues each album they hold (an album folder is one, and an
artist or library folder queues its albums) and runs Fix album on each in turn, one at a
time. The app's window shows the queue, the running folder's progress and the
history, and offers each half's undo, the cover fixes, and any proposed cover on a finished
run.

Everything but the manifest and the icons is the dock kit's: the queue, the runs, the run
history, the notifications, the app, and every option below. `dock.py` only locates the
kit, names the manifest beside it, `tagsmith.dock.json`, and passes the shared
`library_walk` as the rule for which albums a dropped folder holds. The kit's own docs,
`dock_kit.md`, `dock_kit_manifest.md` and `dock_kit_app.md` in the kit's folder, cover
the queue, the history, the Quick Action and the app in full.

## What a drop runs

For each queued album, the dock runs this project's `tagsmith.py`, by its absolute path,
whatever folder it was started from:

```text
python <this project>/tagsmith.py fix --album <the album folder> --progress-lines
```

`python` is the interpreter that installed the Quick Action or the app, so install with the
interpreter that holds the project's dependencies (`mutagen`, `Pillow`, and `numpy`, `tagsmith.md`,
"Prerequisites"). Fix album runs the tag fixes, then the picture-unchanged art fixes (the
metadata strip and the `folder.jpg` sidecar), then a cover search when the cover is missing
or under the minimum, then, for a cover far from square, both crop previews
(`fix/fix.md`). Each half keeps its own run, so each has its own undo.

`--progress-lines` makes Fix album print `record: .tagsmith/fix/<run id>/` first, naming
the record the window reads while the run goes on, then `tags: track <n> of <total>` and
`art: track <n> of <total>` as each half finishes a track, which the window shows as the
run's progress with a bar. A stage that counts no tracks is named instead: `Checking the
cover`, `Preparing the cover` (the longest part for a very large one), and `Finding a cover`. A run may take up to 30 minutes, since the cover search asks
remote sources; past that it is stopped and recorded as timed out.

A drop does not get your shell's environment. Finder starts it with a minimal `PATH`, so
the Quick Action's install bakes in the `PATH` of the shell that ran it, which is how the
art half finds `jpegtran` for its lossless strip: install again after changing your
`PATH`. Nothing else is carried, and the shell reads only `~/.zshenv`, so a config folder
moved with `XDG_CONFIG_HOME` in a shell profile is not seen: a drop reads `rules.toml` and
`sources.toml` from `~/.config/tagsmith/`, the default place (`art/art.md`, "Sources").

Only folders are taken: a dropped file is refused, with a notification naming it.

**A dropped folder is split into albums.** An album is one job, disc folders and all. An
artist folder queues each of its albums, and a library folder each album of each artist;
an album with no `.mp3` in it is left out of them, and a drop that finds no album says
so and queues nothing. Inside the **Music library folder** of the Settings window
(`~/Music/Albums` until it is set) a folder's depth says which of the three it is, as
the **Library** toolbar actions read it. Elsewhere its contents do; `library_walk.md` in
the shared library's folder has the rules and their limits. More than 50 albums asks
before queuing any.

## The notification

Its title is the album folder's name, and its message is the result Fix album words at the
end of its counts line (`fix/fix.md`, "Output"), such as:

```text
Cover metadata removed, picture unchanged. 1 suggestion
```

It says what changed (tags, the cover's metadata, extra covers, a new `folder.jpg`), or
`Nothing changed`, then what is left: errors, things to review, and suggestions. A cover a
little off square is a suggestion. A cover over the size limit is fine as it is, so it is
neither: its row offers Shrink cover but counts nothing. A counts line with no result, from
before it was written, reads `Finished`.

The Dock icon's badge counts a run when `<look>` is above 0. `<look>` adds up the errors and
every count that asks for a decision: `square`, `square big`, `proposed`, `proposed big`,
`no cover found`, `shared`, `shared small`, `shared small unfound`, and `small unfound`.
`coverless` is not counted: an album with no cover at all counts through `no cover found` or
`proposed`, and one whose only cover is unreadable is not counted. A shared cover under the
minimum with none found counts once, through `shared small unfound`, and one that every track
carries through `small unfound`, neither through `no cover found` too. The run reads only a
counts line carrying all four shared-cover fields (`fix/fix.md`, "Output"); one without
`small unfound`, from before that count, reads it as `0`.
A run that exits non-zero adds `, exit N`; one that prints no counts line reads `finished
(exit 0)` when it exits `0`, and `failed: <reason>` otherwise, the reason being the last
line the tool wrote to stderr with the folder's full path cut to its name, such as `failed:
…/.tagsmith/lock is held by another run of this album` while a sweep or another run holds
the album.

## The Dock app

The window lists, under **Now**, the running folder with its progress and a bar, and the
folders waiting; under **Done**, the current session's finished runs. On launch, **Done**
starts clean so previous sessions do not clutter the window; click **Restore history** to
bring back earlier runs from disk. A folder dropped on the icon or the window runs **Fix
album**. A finished run that is still its folder's newest row offers other actions in
grouped menus on its row and on its notification:

| Action | Runs (each with `--album <the folder>`) | Offered on | When |
| --- | --- | --- | --- |
| **Fix album** | `fix --progress-lines`, as a drop does | a drop | |
| **Fix album again** | the same as **Fix album** | every row, not its notification | always, even after an undo or a run that changed nothing |
| **Cover → Choose cover…** | `art --mode apply --cover <file> --progress-lines` | every row | always; opens a file picker for `.jpg`, `.jpeg`, or `.png` and shows Center crop / Split previews if the chosen image is far from square |
| **Cover → Shrink cover** | `art --mode apply --shrink --progress-lines` | Fix album | the cover is over the size limit |
| **Cover → Square cover** | `art --mode apply --square --progress-lines` | Fix album | the cover is a little off square |
| **Cover → Use shared cover** | `art --mode apply --cover common --progress-lines` | Fix album | the tracks do not all carry one cover, and the cover most tracks share is readable and not under the minimum (`shared` is above 0) |
| **Cover → Use track's cover…** | `art --mode apply --cover track:<rel_path> --progress-lines` | every row | always; opens a file picker inside the album folder for an `.mp3` and applies that track's embedded cover to every track and `folder.jpg` |
| **Cover → Search for cover** | `art --mode find --force` | every row | always; read-only online cover search that writes proposals and offers Use this cover / crop actions on its row |
| **Undo → Undo art** | `art --mode undo --pending --progress-lines` | every row | the undo state names an art run (and no tag or identify undo is pending ahead of it) |
| **Undo → Undo tags** | `album --mode undo --pending --progress-lines` | every row | the undo state names a tag run (and no art or identify undo is pending ahead of it) |
| **Undo → Undo track tags…** | `album --mode undo --pending --track <file> --progress-lines` | every row | the undo state names a tag run (and no art or identify undo is pending ahead of it); opens a file picker inside the album folder for one `.mp3` |
| **Undo → Undo album gain** | `health --mode undo --check gain --progress-lines` | every row | always; asks first, reversing the latest MP3Gain album loudness change |
| **Undo → Undo genre map** | `health --mode undo --check genres --progress-lines` | every row | always; asks first, reversing the latest genre map rewrite from raw tag backups |
| **Undo → Undo identify** | `identify --mode undo --pending --progress-lines` | every row | the undo state names an identify run (and no tag or art undo is pending ahead of it); asks first, restoring the newest pending identify run byte for byte |
| **More → Inspect → Scan album** | `album --mode scan --json` and `art --mode scan --json` | every row | always; read-only preview reporting dirty tags and art findings without writing backups |
| **More → Inspect → Health scan** | `health --mode scan --progress-lines` | every row | always; read-only album integrity, MP3Gain, and genre vocabulary scan |
| **More → Identify → Identify album** | `identify --mode find --json` | every row | always; queries AcoustID/MusicBrainz and writes `.tagsmith-identify/.proposal/proposal.json` only |
| **More → Identify → Review match…** | loopback proposal-review UI on `127.0.0.1` | every row | always; reviews candidate badges/scores/reasons, diffs, MBID fetch, Apply, and Dismiss with CSRF protection |
| **More → Health → Fix album gain** | `health --mode apply --check gain --progress-lines` | every row | always; asks first, applying clip-guarded MP3Gain album loudness |
| **More → Health → Apply genre map** | `health --mode apply --check genres --progress-lines` | every row | always; asks first, rewriting matching genres via `[genres.map]` with lossless raw tag backups |
| **More → Backups → Prune old backups** | `identify --mode prune`, `art --mode prune`, and `album --mode prune` | every row | always; asks first, removing undone/unfinished runs and orphaned fix records while keeping active Undo backups |
| **More → Backups → Clear backups** | `identify --mode accept`, `art --mode accept`, then `album --mode accept` | every row | always; asks first, warning Undo will stop working and Fix album row details and pictures will be discarded |
| **Use this cover** | `art --mode apply --cover candidate --progress-lines` | Fix album, Search for cover | find proposed a cover |
| **Use center crop**, **Use split** (under the found cover's crops) | the same with `--crop center` or `--crop split` | Fix album, Search for cover | find proposed a cover far from square |
| **Use center crop**, **Use split** (under Choose cover… previews) | `art --mode apply --cover preview --crop center` or `--crop split`, with `--progress-lines` | Choose cover… | the chosen image is far from square |
| **Use center crop**, **Use split** (under the square previews) | `art --mode apply --square --crop center` or `--crop split`, with `--progress-lines` | Fix album | the cover is far from square |
| **Library → Sweep → Sweep tags** | `sweep --mode apply --library <folder>` (grouped toolbar menu) | global | always offered; asks before starting |
| **Library → Sweep → Sweep art** | `art-sweep --mode apply --library <folder>` (grouped toolbar menu) | global | always offered; asks before starting |
| **Library → Sweep → Find missing covers** | `art-sweep --mode find --library <folder>` (grouped toolbar menu) | global | always offered; asks before starting (writes proposals only) |
| **Library → Sweep → Restart tag sweep** | `sweep --mode apply --restart --library <folder>` (grouped toolbar menu) | global | always offered; asks first, resetting prior tag sweep progress |
| **Library → Sweep → Restart art sweep** | `art-sweep --mode apply --restart --library <folder>` (grouped toolbar menu) | global | always offered; asks first, resetting prior art sweep progress |
| **Library → Scan → Scan library tags** | `sweep --mode scan --library <folder>` (grouped toolbar menu) | global | always offered; read-only library tag scan |
| **Library → Scan → Scan library art** | `art-sweep --mode scan --library <folder>` (grouped toolbar menu) | global | always offered; read-only library art scan |
| **Library → Identify → Scan library identify** | `identify-sweep --mode scan --library <folder>` (grouped toolbar menu) | global | always offered; read-only scan of MusicBrainz IDs and pending identify proposals |
| **Library → Identify → Find library matches** | `identify-sweep --mode find --library <folder>` (grouped toolbar menu) | global | always offered; asks before starting (writes proposals only) |
| **Library → Identify → Review pending matches…** | loopback proposal-review queue UI on `127.0.0.1` | global | always offered; reviews pending library proposals with candidate switching, MBID fetch, Apply, and Dismiss |
| **Library → Identify → Auto-apply clear matches** | `identify-sweep --mode apply --auto-apply --library <folder>` (grouped toolbar menu) | global | always offered; asks first, applying unambiguous auto-picked proposals offline |
| **Library → Identify → Restart identify sweep** | `identify-sweep --mode find --restart --library <folder>` (grouped toolbar menu) | global | always offered; asks first, resetting prior identify sweep progress |
| **Library → Health → Library health scan** | `health --mode scan --library <folder>` (grouped toolbar menu) | global | always offered; read-only library integrity, gain, duplicate, and genre scan |
| **Library → Health → Fix library gain** | `health --mode apply --check gain --library <folder>` (grouped toolbar menu) | global | always offered; asks before starting |
| **Library → Health → Apply genre map to library** | `health --mode apply --check genres --library <folder>` (grouped toolbar menu) | global | always offered; asks before starting |
| **Library → Backups → Clear library backups** | `identify-sweep --mode accept`, `art-sweep --mode accept`, then `sweep --mode accept` (grouped toolbar menu) | global | always offered; asks first, warning Undo and Fix album history across the entire library will be discarded |
| **Edit rules** | visual `rules.toml` editor on `127.0.0.1` (standalone toolbar button) | global | always offered |

### Settings, secrets, and the rules editor

The Dock app's **Settings** window exposes two settings, four **Cover sources** switches, and two native secrets:

- **Music library folder** (`library_path`, default hint `~/Music/Albums`): passed as `--library` to the **Library** toolbar actions.
- **Auto-refresh Music.app tags after writing tags or art** (`auto_tag_refresh`): passed as `--auto-tag-refresh`. When switched on (or when `[tag_refresh] auto = true` is set in `~/.config/tagsmith/dock.toml`, honoring an absolute `XDG_CONFIG_HOME`), write-performing item actions (including **Fix album gain**, **Undo album gain**, **Apply genre map**, **Undo genre map**, **Undo identify**, and **Review match…**), **Sweep tags**, **Sweep art**, **Restart tag sweep**, **Restart art sweep**, **Auto-apply clear matches**, **Review pending matches…**, **Fix library gain**, and **Apply genre map to library** write a temporary `--changed-list` file and invoke `tag_refresh --tracks-from <list>` afterward if any tracks changed.
- **Cover sources** (`source_apple`, `source_caa`, `source_discogs`, `source_deezer`): native on/off switches for **Apple / iTunes** (`[apple]`), **MusicBrainz / Cover Art Archive** (`[cover_art_archive]`), **Discogs** (`[discogs]`), and **Deezer** (`[deezer]`), reading and atomically writing `enabled = true|false` in `~/.config/tagsmith/sources.toml` (mode `0600`) while preserving comments and sibling keys such as `[discogs].token`.
- **Discogs API token** (`discogs_token`): entered through the dock kit's native macOS SwiftUI Secret Entry Sheet and saved atomically at mode `0600` under `[discogs]` (`token`) in `~/.config/tagsmith/sources.toml`.
- **AcoustID API key** (`acoustid_api_key`): entered through the same native macOS SwiftUI Secret Entry Sheet and saved atomically at mode `0600` as the top-level `acoustid_api_key` key in `~/.config/tagsmith/sources.toml`. Secret bytes never enter HTML, JavaScript, WebViews, `dock-app.json`, or status documents.

**Edit rules** opens a localhost-only (`127.0.0.1`) visual editor for `~/.config/tagsmith/rules.toml` covering `[fields]`, `[characters]`, `[consistency]`, `[capitalization]`, `[art]`, `[health]`, `[genres]`, `[naming]`, `[identify]`, and a Raw TOML view (preserving TOML comments when the visual form is untouched). Every validate and save request is CSRF-protected with a per-session random token, validated through the real loaders (`ts_rules.parse_rules`, `ta_rules.parse_art_section`, and `ti_config.parse_identify_settings`), and written atomically with `os.replace` (refusing symlinks and leaving any existing file untouched on validation errors). Closing the browser tab sends a token-authenticated `sendBeacon` close signal (backed by an idle timeout) so the Dock drainer is released promptly.

**Review match…** and **Review pending matches…** launch a loopback-only (`127.0.0.1:0`) proposal-review browser UI enforcing loopback `Host`/`Origin` checks and a random per-session `X-CSRF-Token` header on all POST endpoints (`/api/apply`, `/api/fetch-mbid`, `/api/dismiss`, `/api/close`; missing/mismatched tokens or non-loopback `Host` return HTTP `403`). It shows the pending album queue, pre-selected candidate badge/score/reasons, candidate radio switcher, per-track before/after diff table (including extra ID3/MusicBrainz frames), MBID/URL paste + Fetch control, and Apply / Dismiss / Next / Close controls, runs post-review `tag_refresh` when enabled, and releases the drainer on tab close (`sendBeacon`) or idle timeout.

The pane's fixed row is one clean row of five controls: Show in Finder, Fix album again
(`arrow.clockwise`), the **Cover** menu (`photo`, holding Choose cover…, Shrink cover,
Square cover, Use shared cover, Use track's cover…, and Search for cover), the **Undo**
menu (`arrow.uturn.backward`, holding Undo art, Undo tags, Undo track tags…, Undo album
gain, Undo genre map, and Undo identify), and the **More** menu (`ellipsis.circle`, divided into
**Inspect**, **Identify**, **Health**, and **Backups** sections: Scan album and Health
scan; Identify album and Review match…; Fix album gain and Apply genre map; Prune old
backups and Clear backups). Stop and Remove live on each row's context menu (with Stop
also shown while a job is actively running).
Every item action except Fix album, Fix album again, Scan album, Search for cover, Health scan, Identify album, and Review match… asks first,
naming the folder and what changes; each picture
change says Undo art reverses it. A button that does not apply is grayed, saying why on
hover: a grayed Undo art says `Nothing to undo in the art`, Shrink cover `The cover is
within the size limit`, and Square cover `The cover is square, or needs a crop choice`. On a
row whose album had no cover an image reader accepts (`coverless`), both say
`No cover to change` instead.

Use shared cover writes the front cover most tracks carry (the earliest track's on a tie)
to every track and `folder.jpg`, its shape and pixels kept and its metadata stripped, as
for any named cover, so a track without it, or with another, gets it. It asks `Put the cover most tracks share on every track of <the folder>? Tracks without
it get it, and folder.jpg too; Undo art reverses it.` Grayed, it names the first of these
that holds:

| Hover text | When |
| --- | --- |
| `The shared cover is too small, and none was found` | the shared cover is under the minimum and Fix album's search found none (`shared small unfound`) |
| `The shared cover is too small; use the found one` | the shared cover is under the minimum and the search proposed one, offered as Use this cover (`shared small`) |
| `No cover to change` | no track carries a cover (`coverless`) |
| `Every track has the same cover` | otherwise, one too small on every track (`small unfound`) included |

It shows no picture: the row's cover is already the shared one, the one it writes.

The art actions read `<N> changed, <E> errors` from the art half's counts line, and the
undos `<N> tracks restored, <E> errors` from undo's, where only the tracks undo put back
count. Every counts line ends with the undo state — `undo tags` and `undo art` (each `0` or
`1`), with `undo identify 1` appended only when identify holds the newest pending run —
which is what the undos' offers read on every row. A line that comes without it (the tool
could not read the state, and said so on stderr) reads as nothing to undo.

### What is left to review

A Fix album row that is still its folder's newest names, above the track table, each thing
its `<look>` counted. The line names the button that settles it where one always does; the
others say what was found, and for `no cover found` and `small unfound` what to do:

| Count | Line |
| --- | --- |
| `square` | `Optional: the cover is 1% off square. Square cover trims it` |
| `square big` | `Embedded cover is 25% off square: pick Center crop or Split below` |
| `proposed` | `Found a cover: Use this cover applies it` |
| `proposed big` | `Found an off-square cover: pick Found, center crop or Found, split below` |
| `no cover found` | `No cover found: use Choose cover… to pick an image file` |
| `shared` | `Tracks disagree on their cover: Use shared cover unifies them` |
| `shared small` | `Shared cover is below minimum size: the found cover can replace it` |
| `shared small unfound` | `Shared cover is below minimum size, and no better one was found` |
| `small unfound` | `Embedded cover is below minimum size, and no better one was found: use Choose cover… to pick a larger image` |
| `errors` | `2 errors: see details below` |
| `shrink` | `Cover is over the size limit: Shrink cover can reduce it (optional)` |

The errors share one line that says how many there are; every other count is `0` or `1`,
so the numbers behind the lines add up to `<look>`. Shrink's is a quiet hint and is not
counted. How far off square is the fix record's `off_square_text` (`fix/fix.md`, "The
record"); a run from before that field says `the cover is off square` instead. It
measures the cover in the tracks; the picture shown may be a different `folder.jpg`. `shared small` always comes with `proposed` or `proposed big`,
whose own line names the buttons. A small cover a little off square shows both its lines,
`square` and `small unfound`. A row from before `small unfound` keeps what it counted then,
`no cover found`, until Fix album runs again. Whole-step errors appear in warning callouts
above the track table, and per-track errors appear in gray under each failed track. To
supply a local cover image file directly from the window, click **Choose cover…** on any
finished album row (or **Search for cover** to retry online cover search).

### Undo order

Undo is 3-way last in, first out across tags, art, and identify, and the window keeps the
order without refusing a click: only the newest pending half is offered, while the other
two are grayed with `Undo tags first`, `Undo art first`, or `Undo identify first`. Once
that newest run is undone, the next newest pending half becomes offered. For example, a
Fix album that changed both tags and art offers Undo art; after Shrink cover, Undo art
undoes the shrink, a second Undo art undoes Fix album's art run, and Undo tags then
undoes its tag run, leaving the folder as it was (and an identify apply run on top of
those offers Undo identify first, appending `undo identify 1` to the counts line only
while identify is next to undo). With nothing left in any of the three halves, each undo
reports nothing to undo (such as `Nothing to undo in the tags`). An undo that leaves a
track alone because it changed since the run keeps that run pending, so the window offers
the same undo again, and it reports the same track; that is the tools' guard working, not
a fault.

### Covers and pictures

Every row of the Done list has the folder's cover beside its title, and every row's pane
shows a cover too, its caption giving the size in pixels, the file's size, and how far it
is from square (`7200 × 7278 · 1.3 MB · 1% off square`). A row whose run wrote art shows
the cover **Before** and **After** it, with `No cover` for a side that had none, so an
older row still shows what its own run did. A Fix album run that rewrote the cover's file
and left every pixel alone shows the one picture, labeled **Picture unchanged**. Undo art's pair is what the undo took away and
what it put back. The pictures are the ones the run saved inside its own record folder
(`art/art.md`, "The cover before and after"), so the window writes nothing into the album.
A row with no pair of its own shows the **Current** cover: one that changed no art, an
Undo tags row, or a run from before the pairs were kept.

A Fix album, Search for cover, or Choose cover… row may also show pictures beside the
current cover, each with the button that applies it beneath; when that run changed the
picture too, its **Before** comes first:

| Picture | File, under `.tagsmith-art/` | Button |
| --- | --- | --- |
| Found cover | `.proposal/proposal.jpg` (or `.png`) | Use this cover |
| Found, center crop | `.proposal/proposal-center.jpg` (or `.png`) | Use center crop |
| Found, split | `.proposal/proposal-split.jpg` (or `.png`) | Use split |
| Center crop | `.previews/proposal-center.jpg` (or `.png`) | Use center crop |
| Split | `.previews/proposal-split.jpg` (or `.png`) | Use split |

A picture shows only while its button is offered, so a found cover's pictures and the
square previews never mislead, even when both sets of files are on disk. A proposal used
from the command line meanwhile makes Use this cover fail with the tool's own
`run --mode find again`, shown as a failed run.

### The tracks pane

A Fix album row reads its own record, `.tagsmith/fix/<run id>/record.json`, which Fix album
rewrites after each step, so the rows fill in as it runs: each track's Tags and Art
verdicts, with `changed` done, `unchanged` and `not reached` quiet, and `error` marked for a
look. Every other row reads the run its `backup:` line names,
`.tagsmith/<run id>/manifest.json`, `.tagsmith-art/<run id>/manifest.json`, or
`.tagsmith-identify/<run id>/manifest.json`: each track's
apply outcome, with no other column, since a column saying whether an undo put the track
back read "false" on every apply. A failed track has a gray line under it, the error the
run recorded.

A changed track lists under it what changed, in plain words: `Title: "quiet morning" →
"Quiet Morning"`, `Removed Encoded by`, `cover replaced`. The window shows at most five
lines for a track, the last reading `and <n> more` when there are others; the record holds
them all. A change that touched no one track, such as `Created folder.jpg`, is noted above
the table. An Undo art, Undo tags, or Undo identify row reads the record of the run it undid, so it shows
each track's result there but none of its change lines or notes: they name what that run
did, which the undo has just taken back.

The cover is the first of `folder.jpg`, `folder.jpeg`, `folder.png`, `cover.jpg`,
`cover.jpeg`, `cover.png`, `front.jpg`, and `front.png` in the folder, matched without
regard to case (`folder.jpg` first, since the art half writes that sidecar), then the
picture embedded in the first track that carries one. Without any, a running row shows the
app's icon, and a finished one `No cover`.

Stop, in the window, sends each action the Ctrl-C signal, so the tools finish the track in
hand and record where they stopped; each is given two minutes before it is killed.

## Undo by hand

Undo by hand as the window does, newest first, typed in this project's root folder:

```bash
python tagsmith.py identify --album "<the folder>" --mode undo --pending
python tagsmith.py art --album "<the folder>" --mode undo --pending
python tagsmith.py album --album "<the folder>" --mode undo --pending
```

## Install the Quick Action

Install only from the repository's main checkout, after this folder has landed, and with
the interpreter that holds the project's dependencies, in the shell whose `PATH` drops
should use:

```bash
python dock/dock.py --mode install-quick-action
```

That writes `~/Library/Services/Tagsmith: Fix album.workflow` (Finder shows the colon in
that file name as a slash), baking in that interpreter, `dock/dock.py`'s own path, and
your `PATH`, so move the project, or change your `PATH`, and install again.

macOS lists a new Quick Action switched off, in neither menu. One of install's closing
lines says how to switch it on, once: right-click a folder, choose Quick Actions >
Customize…, and tick **Tagsmith: Fix album**. It then sits under right-click > Quick
Actions, and the tick is kept when you install again. Finder keeps showing a Quick
Action's old menu image, or none, until it is relaunched, as install's last line says.
To remove the Quick Action:

```bash
python dock/dock.py --mode uninstall-quick-action
```

## Install the app

From this project's root folder in the repository's main checkout (the kit refuses a
linked worktree), with the interpreter that holds the project's dependencies:

```bash
python dock/dock.py --mode install-app
```

That builds the app's Swift package, draws its icon from the three drawings in `icon/`,
signs it with the identity the signing setting names, and installs
`~/Applications/Tagsmith.app`. Open it once afterwards, so macOS asks whether it may post
notifications. Install needs Xcode's command-line tools, Inkscape for the icon, and a
signing identity; the kit's `dock_kit_app.md` lists each refusal and step. Install again
after moving the project: its path is baked in. To remove it:

```bash
python dock/dock.py --mode uninstall-app
```

## Options

The kit's options, through `dock.py` (run with `--help` to list them with their defaults):

| Option | Default | Description |
| --- | --- | --- |
| `--mode` | required | `enqueue`, `drain`, `enqueue-and-drain`, `status`, `stop`, `remove`, `forget`, `install-quick-action`, `uninstall-quick-action`, `install-app` or `uninstall-app`. |
| `--items` | none | The folders to queue; taken by `enqueue` and `enqueue-and-drain` only. |
| `--action` | `run` | What those two queue the folders for: any action above by its name, such as `undo-art`. |
| `--yes` | off | Those two only: queue more than 50 albums from dropped folders without asking first. |
| `--job` | none | The job `stop`, `remove` and `forget` act on. |
| `--rows` | `5` | How many history rows `--mode status` shows. |
| `--format` | `text` | `--mode status`'s output: `text`, or `json` for the app. |
| `--python` | this interpreter | `install-app` only: `=<path>` for the interpreter the app runs every action with. |
| `--signing-config` | `~/.config/swift_gate/signing.toml` | `install-app` only: the signing setting naming the identity. |

`--mode status` prints how many folders are waiting, whether a run is going on, and the
newest history rows. The queue and history live in
`~/Library/Application Support/tagsmith-dock`.

## Exit codes

These are for a run typed by hand. A drop from Finder ignores them, so it never raises an
alert; its notifications say how each folder went.

| Code | When |
| --- | --- |
| `0` | Every folder was queued and every run exited `0`. |
| `1` | A folder was refused, or its run failed. |
| `2` | The dock could not run (the kit's doc lists why), or a shared library it imports is missing or shadowed: see *Exit Codes* in `tagsmith.md`. |

## Tests

`test_dock.py` loads the manifest from its real path, builds each action's command and
checks every art action's full command, checks the pictures, the tracks guides against
the outcomes the records hold, and the reading of a counts line without the undo state,
and runs `dock.py` with `--help` and `--mode status --format json` in a fresh interpreter
under a temporary home, where it also imports everything `install-app` reaches. It also
reads Use shared cover's offer and each hover text from counts lines, in cause order, and
the look count with and without an oversized cover.

It folds in the suites under `tests/`, which run the manifest's own commands for real on
albums `tests/dock_case.py` builds. Each run gets only `PATH` and a temporary `HOME`
whose `.config/tagsmith/` holds the rules and a sources file with every source off, the
config a Finder drop reads. `test_dock_stack.py` walks the full undo stack: Fix album,
Shrink cover, Undo art twice, and Undo tags in that order, each offered by the previous
row's values read the way the app reads them, ending with the album byte for byte as it
was. It also shows that the stack's offers break if Undo tags loses its rule or its
`Undo art first` cause. It then runs Fix album and Square cover on a cover a little off
square. `test_dock_entry6.py` checks what the status document tells the window to show:
the cover flags, each action's before and after, the changes and notes, and Fix album's
review lines against its counts. `test_dock_entry6_queue.py` puts Fix album, Square cover,
and every undo through the kit's own queue, with a fake notifier, and reads each path the
manifest names in the records those runs wrote, opening every picture.
`test_dock_pictures.py` runs Fix album on a cover far from square and Use center crop
under the preview it wrote. It plants a proposal with art's find, run in process with a
fake Deezer answer so no socket opens, and then runs Use this cover and Undo art, whose
records say there was no cover on one side. It also checks Shrink's and Square's hover
text after Fix album on an album with no cover, on one whose cover is within the limits,
and on one whose shared cover is too small, which is also one thing to review and not
two. Additional suites under `tests/` cover the rules-editor server, health and identify
dispatch and servers, tag-refresh discovery, and undo/queue edge cases. Nothing there
installs a Quick Action or the app, or posts a notification.
