# `tagsmith art-sweep` Sample

Hand-verification sample for `art_sweep.py`: two synthetic albums built with the art
tool's sample builder (generated images and invented names, no real recordings), swept
read-only and then applied.

## Build

```bash
LIB=/path/to/scratch/Music
python ../../art/samples/build_bad_art_album.py --output "$LIB/Example Band/Bad Art Album"
python ../../art/samples/build_bad_art_album.py --output "$LIB/Example Band/Bad Art Album Two"
```

Use a `rules.toml` of your own (`--rules`), or the built-in defaults, and point
`XDG_STATE_HOME` at a scratch folder so the ledgers stay out of your real state.

## Scan

```bash
python ../art_sweep.py --library "$LIB" --mode scan
```

Each album has the same five findings the art sample documents, so every check below
counts 2 albums and names both:

| Check | Why |
| --- | --- |
| `not_square` | The 1250 by 1000 cover. |
| `has_metadata` | EXIF and a comment on that cover. |
| `several_images` | Track 1 also carries a back cover. |
| `tracks_differ` | The three tracks carry different covers. |
| `sidecar_missing` | No `folder.jpg` beside the tracks. |

`find would search` is 0: both albums have a usable cover.

## Apply

```bash
python ../art_sweep.py --library "$LIB" --mode apply --dry-run
python ../art_sweep.py --library "$LIB" --mode apply
python ../art_sweep.py --library "$LIB" --mode apply
```

The dry run visits both albums and changes nothing. The second command strips the
metadata and writes `folder.jpg` in each (the squaring and the back cover stay: those are
per-album picture choices), so a scan afterward lists only `not_square`,
`several_images`, and `tracks_differ`. The third skips both albums as already done. Undo one with
`python ../../art/art.py --album "$LIB/Example Band/Bad Art Album" --mode undo`.

## Find

`--mode find` needs the network and asks the sources only for albums with no usable cover,
so it has nothing to do on this library. Build an album with no pictures in a library of
your own to see the proposal list.
