# `build_bad_art_album.py`

Builds the synthetic album that `samples/README.md` walks through, for hand-verifying
`tagsmith art`: three silent MP3 tracks and no sidecar. Track 1 carries a 1250 by 1000
front cover with EXIF and a JPEG comment, plus a back cover; tracks 2 and 3 each carry
their own square front cover. Every image is generated and every name invented: no real
recording or personal data is included.

## Prerequisites

- Python >= 3.12 with `mutagen` and Pillow installed (see
  `pyproject.toml`).

## Usage

```text
python samples/build_bad_art_album.py --output <dir>
```

## Options

| Option | Required | Default | Description |
| --- | --- | --- | --- |
| `--output` | Yes | - | Album folder to create; refused when it already exists. |
| `--help` | No | - | Show CLI usage and prerequisites, then exit `0`. |

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | The album was built. |
| `2` | `--output` already exists, or the arguments are invalid. |
