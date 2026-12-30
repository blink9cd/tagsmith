# `tagsmith fix` Sample

Hand-verification sample for `fix.py`: the project's synthetic sample album (three
silent MP3s with invented names, built at run time), fixed in one run with the sample's
own `rules.toml` and every cover source switched off, so nothing touches the network.

## Build

Run from the project root and build into a scratch folder outside the repository:

```bash
SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/tagsmith-fix.XXXXXX")"
ALBUM="$SCRATCH/sample_album"
python samples/build_sample_album.py --output "$ALBUM"
printf '[%s]\nenabled = false\n' apple cover_art_archive discogs deezer > "$SCRATCH/sources.toml"
chmod 600 "$SCRATCH/sources.toml"
```

## Run

```bash
python tagsmith.py fix --album "$ALBUM" --rules samples/rules.toml \
  --sources "$SCRATCH/sources.toml" --progress-lines
```

Expected, with the run ids taken from the clock (the two are often the same second):

```text
record: .tagsmith/fix/<run id>/
backup: .tagsmith/<run id>/
tags: track 1 of 3
tags: track 2 of 3
tags: track 3 of 3
```

then the report: the first two tracks `changed` in the tags and renamed to the
`NN - Artist - Title.mp3` pattern, the clean third track `unchanged`, the art half
`unchanged` on all three (the sample's cover is a stand-in no image reader accepts, so
nothing is stripped and no sidecar is written), `find: not_needed`, and the counts line
last, its `coverless` at `1` because that stand-in is the only cover the tracks carry:

```text
tags changed 2 · art changed 0 · errors 0 · shrink 0 · square 0 · square big 0 · proposed 0 · proposed big 0 · no cover found 0 · shared 0 · shared small 0 · shared small unfound 0 · coverless 1 · small unfound 0 · undo tags 1 · undo art 0
```

The exit code is `0`. `"$ALBUM/.tagsmith/fix/<run id>/record.json"` lists the three
tracks by their new names, with `tags_run` set and `art_run` `null`.

## Undo

```bash
python tagsmith.py album --album "$ALBUM" --mode undo --pending
```

restores both renamed tracks; the fix record stays, as a pointer to a run now undone.
Remove `$SCRATCH` when done.
