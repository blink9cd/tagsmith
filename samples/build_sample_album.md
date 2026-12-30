# `build_sample_album.py`

Builds the synthetic sample album that `samples/README.md` walks through: three minimal
silent MP3 files carrying non-standard frames (`TENC`, `TSSE`, `PRIV`, `TXXX:Encoder`,
ripper `COMM`, kept `COMM`, unruled `TXXX:CustomNote`, `TCOM`), hard-protected frames
(`USLT`, `APIC`, `TXXX:MP3GAIN_MINMAX`, `TSOA`, plus an APEv2 `MP3GAIN_MINMAX` item),
untypable characters (subscript `₂`, curly apostrophe `’`, en dash `–`, ellipsis `…`,
NBSP, accented `é`), and one clean track. For the consistency checks it adds an
ID3v2.3 tag to upgrade, a stray APEv2 item beside the MP3Gain one, unpadded track
numbers, a doubled space, a featuring credit, an album sort value that copies the
album title but for case and spacing (so `sort_fields = "fix"` rewrites it), and two
filenames off the `NN - Artist - Title.mp3` pattern, so a run with `samples/rules.toml`
exercises the consistency fixes, the ID3v2.4 upgrade, the opt-in rename, and its
lossless undo. The artist, titles, and album are invented placeholders; no real audio
or personal data is included.

## Prerequisites

- Python >= 3.12 with `mutagen` installed (see `pyproject.toml`).

## Usage

```text
python samples/build_sample_album.py --output <dir>
```

## Options

| Option | Required | Default | Description |
| --- | --- | --- | --- |
| `--output` | Yes | - | Destination album folder to create; must be missing or empty. |
| `--help` | No | - | Show CLI usage and prerequisites, then exit `0`. |

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | The sample album was created. |
| `2` | `--output` already exists as a file or non-empty directory, or CLI arguments are invalid. |
