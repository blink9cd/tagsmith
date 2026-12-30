# tagsmith dock samples

A hand run of `dock/dock.py` on tagsmith's invented sample album, with no real music and
no change to your own home folder. It drops the sample album through the dock's queue, as
the Quick Action would, under a temporary `HOME`, so the queue, the history, and the
config Fix album reads all land there. Nothing reaches the network: the sample's cover
needs no search, and the sources file below switches every source off anyway. The drain
step, and the refused file below, each post a real notification.

Run it from this project's root folder with Python 3.12 or later and the project's
dependencies installed (`tagsmith.md`, "Prerequisites"), in a shell with no
`XDG_CONFIG_HOME` set, so Fix album reads its config from the temporary home. Build the
sample album, and put the sample rules and a sources file with every source off where a
drop reads them:

```bash
PROJECT_DIR="$PWD"  # run from the project's root folder
HOME="$(mktemp -d "${TMPDIR:-/tmp}/tagsmith_dock_sample.XXXXXX")"
export HOME
mkdir -p "$HOME/.config/tagsmith"
cp "$PROJECT_DIR/samples/rules.toml" "$HOME/.config/tagsmith/rules.toml"
for name in apple cover_art_archive discogs deezer; do
  printf '[%s]\nenabled = false\n' "$name"
done > "$HOME/.config/tagsmith/sources.toml"
chmod 600 "$HOME/.config/tagsmith/sources.toml"
python "$PROJECT_DIR/samples/build_sample_album.py" --output "$HOME/sample_album"
python "$PROJECT_DIR/dock/dock.py" --mode status
```

`status` prints `pending: 0`, `drainer: not running` and `history: none yet`.

The next command runs Fix album for real on the sample album, as a drop does. It posts
one notification titled `sample_album`, and prints that folder's summary line and
`ran 1 item`:

```bash
python "$PROJECT_DIR/dock/dock.py" --mode enqueue-and-drain --items "$HOME/sample_album"
python "$PROJECT_DIR/dock/dock.py" --mode status --format json
```

The summary reads `2 tag changes`: the sample rules fix two of the three tracks' tags, and
the sample's cover needs no art change. The status
document's one history row carries that summary, action `run`, and the values the window
offers its buttons from, among them `undo_tags` `1` and `undo_art` `0`: Undo tags is
offered, and Undo art is grayed, saying `Nothing to undo in the art`. Its `actions` list
the actions in button order, with Fix album's five pictures.

Only the sample's first track carries a cover, and its picture is a stand-in no image
reader can open, so the tracks disagree but have no readable cover to share: the row's
values hold `coverless` `1` and `shared` `0`, and Use shared cover is grayed, saying
`No cover to change`. `coverless` is not counted, so the summary names
nothing to review, and none of the review lines listed under Fix album's `callouts` in the
status document applies.

The window lists what changed in each track from the run's record. To read the same lines:

```bash
cat "$HOME"/sample_album/.tagsmith/fix/*/record.json
```

The first track's `changes` hold lines such as `Removed Encoded by` and
`Renamed to 01 - The Invented Quartet - Cafe - H2O.mp3`, and the third's list is empty.
The record holds every line. The window shows at most five for a track, the last of them
reading `and <n> more` when there are others, so the first track's `Renamed to` line is in
the record alone.
`notes` is empty and `media` is `null`, since the art half changed nothing; a run that
did names its cover before and after there, as files beside the record.

Undo it through the queue, as the app's Undo tags button does, posting a second
notification, `2 tracks restored, 0 errors`:

```bash
python "$PROJECT_DIR/dock/dock.py" --mode enqueue-and-drain --action undo-tags --items "$HOME/sample_album"
```

To see the lines the app's window reads without the queue or a notification, run Fix
album itself as a drop runs it:

```bash
python "$PROJECT_DIR/tagsmith.py" fix --album "$HOME/sample_album" --progress-lines
```

It first prints `record: .tagsmith/fix/<run id>/`, naming the record the window's tracks
pane reads while the run goes on, then the tag half's `backup:` line, `tags: track 1 of
3` to `tags: track 3 of 3`, the art half's `Checking the cover` and `Preparing the cover`,
and the report, ending with the counts line, whose `result` is what the row reads:

```text
tags changed 2 · art changed 0 · errors 0 · shrink 0 · square 0 · square big 0 · proposed 0 · proposed big 0 · no cover found 0 · shared 0 · shared small 0 · shared small unfound 0 · coverless 1 · small unfound 0 · undo tags 1 · undo art 0 · result 2 tag changes
```

Dropping a file instead of a folder is refused:

```bash
touch "$HOME/notes.txt"
python "$PROJECT_DIR/dock/dock.py" --mode enqueue --items "$HOME/notes.txt"
```

It prints `refused <HOME>/notes.txt: this tool takes folders, not files` and
`queued 0 items, refused 1`, and exits `1`.

The sample installs neither the Quick Action nor the Dock app: both are installed from
the repository's main checkout only (`../dock.md`, "Install the Quick Action" and
"Install the app").
