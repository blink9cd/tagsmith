# tagsmith

One command for MP3 library tag hygiene: `tagsmith album`, `tagsmith art`,
`tagsmith art-sweep`, `tagsmith fix`, `tagsmith health`, `tagsmith identify`,
`tagsmith identify-sweep`, and `tagsmith sweep`.

`tagsmith.py` is a thin dispatcher. Its own parser reads only the command name and
`--version`; everything after the command goes untouched to that tool's `main()`, whose
parser and companion doc stay the authority on its options. Each tool also runs alone as
its own folder's entry script, and only the chosen tool's code is loaded.

## Commands

| Command | Runs | What it does | Companion doc |
| --- | --- | --- | --- |
| `album` | `album/album.py` | Inspects, normalizes, backs up, undoes, prunes, and accepts one album's MP3 ID3 tags | `album/album.md` |
| `art` | `art/art.py` | Checks, finds, and safely fixes one album's cover art, with undo | `art/art.md` |
| `art-sweep` | `art_sweep/art_sweep.py` | Scans a library's cover art read-only, collects proposals under rate limits, or applies safe fixes resumably | `art_sweep/art_sweep.md` |
| `fix` | `fix/fix.py` | Runs one album's tag fixes, picture-unchanged art fixes, cover search, and crop previews | `fix/fix.md` |
| `health` | `health/health.py` | Checks audio integrity, MP3Gain loudness, duplicates, and genre vocabulary, with reversible gain and genre fixes | `health/health.md` |
| `identify` | `identify/identify.py` | Identifies one album via AcoustID and MusicBrainz, previews diffs, and applies ID3v2.4 tags with lossless undo | `identify/identify.md` |
| `identify-sweep` | `identify_sweep/identify_sweep.py` | Scans a library's MBIDs and proposals, searches online under shared pacing, applies clear winners offline behind opt-in, or accepts backups | `identify_sweep/identify_sweep.md` |
| `sweep` | `sweep/sweep.py` | Scans a music library read-only, runs a resumable apply sweep, or accepts backups library-wide | `sweep/sweep.md` |

Run `python tagsmith.py COMMAND --help` for that command's full options and defaults.

## Install

Needs Python 3.12 or newer. Install into a virtual environment:

```bash
python3 -m venv .venv
# shellcheck source=/dev/null # the activate script exists only once the line above has run
source .venv/bin/activate
pip install .
```

To run the test suites as well, install the `test` extra:

```bash
pip install ".[test]"
```

Optional external programs on `PATH`:

- `jpegtran` (from `libjpeg-turbo`, e.g. `brew install jpeg-turbo` or `apt install libjpeg-turbo-progs`) for lossless JPEG metadata stripping (`art`, `fix`).
- `ffmpeg` and `mp3gain` for `health` audio integrity, fake-320 detection, and loudness normalization.
- `fpcalc` (Chromaprint) for `health` duplicate fingerprinting and `identify` AcoustID lookup.

## Usage

```text
python tagsmith.py [--version] COMMAND [the command's own options]
```

Quick start (read-only scan of one album folder):

```bash
python tagsmith.py album --album path/to/album --mode scan
```

## Exit codes

| Code | When |
| --- | --- |
| `0` | `--help`, `--version`, or a clean run. |
| `2` | No command, an unknown command, an option before the command, or a missing/shadowed shared library. |
| any other | The chosen sub-tool's own exit code (see each tool's companion doc). |

## From Finder and the Dock

On macOS, `dock/dock.py` installs a Finder Quick Action (**Tagsmith: Fix album**) and a
Dock app (**Tagsmith**). See `dock/dock.md` for installation and usage.

## Samples

`samples/README.md` documents building and hand-verifying a synthetic sample album.

## Tests

Run each suite from the repository root after `pip install ".[test]"`:

```bash
python test_tagsmith.py
python tagsmith_project/test_tagsmith_project.py
python samples/test_build_sample_album.py
python album/test_album.py
python sweep/test_sweep.py
python art/test_art.py
python art_sweep/test_art_sweep.py
python fix/test_fix.py
python health/test_health.py
python identify/test_identify.py
python identify_sweep/test_identify_sweep.py
python dock/test_dock.py
```

## License

tagsmith is free software, licensed under the GNU Affero General Public License, version 3 or
(at your option) any later version (`AGPL-3.0-or-later`).
