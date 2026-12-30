# `tagsmith art` Sample

Hand-verification sample for `art.py`: a synthetic album with badly kept cover art, built
from generated images and invented names (no real recordings).

## Build and scan

```bash
python build_bad_art_album.py --output /path/to/scratch/Bad\ Art\ Album
python ../art.py --album "/path/to/scratch/Bad Art Album" --mode scan
python ../art.py --album "/path/to/scratch/Bad Art Album" --mode apply --dry-run
python ../art.py --album "/path/to/scratch/Bad Art Album" --mode apply --square --crop center
python ../art.py --album "/path/to/scratch/Bad Art Album" --mode undo
```

Scan with `--rules` pointing at a file of your own, or leave it off to use your own
`rules.toml` if you have one (the built-in defaults otherwise).

## What the scan must report

The builder writes three MP3s: track 1 carries a 1250 by 1000 front cover with EXIF and
a JPEG comment plus a back cover; tracks 2 and 3 each carry their own square cover; there
is no sidecar. Scan lists exactly:

| Check | Why |
| --- | --- |
| `not_square` | 1250 by 1000 is a big mismatch (25 percent), so the default is a center crop to 1000 by 1000, with a split as the alternative. |
| `has_metadata` | The cover carries EXIF and a comment. |
| `several_images` | Track 1 also carries a back cover. |
| `tracks_differ` | The three tracks do not carry one cover. |
| `sidecar_missing` | No `folder.jpg` beside the tracks. |

`apply --dry-run` plans only the picture-unchanged fixes (strip the metadata, write the
sidecar). `apply --square --crop center` writes the squared cover on every track and the
sidecar. `undo` restores every track and removes the sidecar, byte for byte.

## Exit codes

`scan` exits `0` whatever it finds. `apply` exits `0` when it did what it planned, `2`
when it refused (for a big mismatch it refuses `--square` alone and writes two previews to
`.tagsmith-art/.previews/`; rerun with `--crop center` or `--crop split`).
