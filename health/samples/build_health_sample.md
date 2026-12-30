# `build_health_sample.py`

Builds the synthetic album and `rules.toml` that `samples/README.md` walks through for
hand-verifying `tagsmith health`. Writes two silent MP3 tracks with invented names and
near-duplicate genres (`Punk-Pop` and `Pop Punk`) plus a sample `rules.toml` configuring
`[health]` and `[genres]`.

## Prerequisites

- Python >= 3.12 with `mutagen` installed (see `pyproject.toml`).

## Usage

```text
python samples/build_health_sample.py --output <dir>
```

## Options

| Option | Required | Default | Description |
| --- | --- | --- | --- |
| `--output` | Yes | - | Output folder to create; refused when it already exists. |
| `--help` | No | - | Show CLI usage and prerequisites, then exit `0`. |

## Exit Codes

| Code | Meaning |
| --- | --- |
| `0` | The sample folder was built. |
| `2` | `--output` already exists, or the arguments are invalid. |
