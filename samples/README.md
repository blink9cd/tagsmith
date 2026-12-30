# `tagsmith` Samples

A self-contained hand-verification walk-through for `tagsmith`. `build_sample_album.py`
generates three synthetic silent MP3s at run time (no audio binaries are committed). The
artist, titles, and album are invented placeholders. The tracks carry:

- **Non-standard frames:** `TENC`, `TSSE`, `PRIV:com.example.sample`, `TXXX:Encoder`,
  ripper `COMM:eng:Rip` (removed by `rules.toml`), personal `COMM:eng:MyNotes` and
  `TCOM` (kept by `rules.toml`), and `TXXX:CustomNote` (unruled, left untouched).
- **Hard-protected frames:** `USLT`, `APIC`, `TXXX:MP3GAIN_MINMAX`, and `TSOA`, which
  the field rules never remove, plus an APEv2 `MP3GAIN_MINMAX` item.
- **Untypable characters:** subscript `₂`, curly apostrophe `’`, en dash `–`,
  ellipsis `…`, NBSP, and accented `é`.
- **Consistency problems:** an ID3v2.3 tag on the first track, a stray APEv2
  `Comment` item beside its MP3Gain item, unpadded track numbers (`1/3`, `2/3`), a
  doubled space in an artist, a `(feat. ...)` credit in a title, an album sort value
  (`TSOA`) that copies the album title but for its case and a doubled space (the only
  kind of sort value `sort_fields = "fix"` rewrites), and two filenames that do not
  follow the `NN - Artist - Title.mp3` pattern.
- **Clean track:** `03 - The Invented Quartet - Clean Track.mp3`, already ID3v2.4 and
  correctly named, reported as `unchanged` and never rewritten.

`rules.toml` turns the consistency checks on with a `[consistency]` table and opts in to
track renames with `rename_tracks = true`. A rules file without that table
reports the same findings but writes none of them, and never renames a file.

## Prerequisites

- Python >= 3.12 with `mutagen` installed (see `pyproject.toml`).

## 1. Build the Sample Album

Run from the project root and build into a scratch library outside the repository,
laid out as `<library>/<Artist>/<Album>` so the sweep check at the end finds it:

```bash
SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/tagsmith-sample.XXXXXX")"
ALBUM="$SCRATCH/library/The Invented Quartet/sample_album"
python samples/build_sample_album.py --output "$ALBUM"
```

Record the pre-run file names and SHA-256 hashes:

```bash
(cd "$ALBUM" && shasum -a 256 -- *.mp3) > "$SCRATCH/before.txt"
```

## 2. Read-Only Scan (`--mode scan`)

```bash
python tagsmith.py album --album "$ALBUM" --mode scan --rules samples/rules.toml
```

Exit code `0`. Reports the planned frame removals, kept and unruled frames, untypable
character hits, and, under "Consistency findings", each track's consistency findings
(`sort_fields`, `track_numbers`, `filenames`, `tag_versions`, `whitespace`, and
`featuring`) with its planned rename. "Album notices" lists the folder notice: the
folder name `sample_album` differs from the album title. Folder notices are
report-only; `tagsmith` never moves a folder. Nothing is written, and no `.tagsmith/`
folder is created.

## 3. Dry-Run Preview (`--mode apply --dry-run`)

```bash
python tagsmith.py album --album "$ALBUM" --mode apply --rules samples/rules.toml \
  --dry-run
```

Exit code `0`. Previews the exact per-track changes, including
`rename to 01 - The Invented Quartet - Cafe - H2O.mp3`, with zero disk writes.

## 4. Apply With Raw Tag-Section Backup (`--mode apply`)

```bash
python tagsmith.py album --album "$ALBUM" --mode apply --rules samples/rules.toml \
  --changed-list "$SCRATCH/changed.txt"
```

Exit code `0`. Snapshots raw ID3v2 head and APEv2 tail bytes under
`$ALBUM/.tagsmith/<run-id>/tags/`, then for each dirty track:

- removes the matched non-standard frames and folds untypable characters;
- applies the consistency fixes (`TRCK` becomes `01/03` and `02/03`, the doubled space
  and the featuring credit go, and `TSOA` follows the album title);
- upgrades the first track's tag to ID3v2.4, keeping the `MP3GAIN_MINMAX` APEv2 item
  and dropping the stray `Comment` item;
- renames the first two tracks to `01 - The Invented Quartet - Cafe - H2O.mp3` and
  `02 - The Invented Quartet - Don't Stop... Now.mp3`.

Hard-protected frames and audio bytes are preserved, and the clean third track is left
alone. The report lists every consistency change under "Consistency changes" and prints
`backup: .tagsmith/<run-id>/`. `$SCRATCH/changed.txt` lists the two changed tracks by
their final, renamed paths.

## 5. Lossless Undo (`--mode undo`)

```bash
python tagsmith.py album --album "$ALBUM" --mode undo
(cd "$ALBUM" && shasum -a 256 -- *.mp3) | diff - "$SCRATCH/before.txt"
```

Exit code `0` for both. Undo finds each renamed track under its new name, verifies its
audio payload SHA-256, splices the saved tag bytes back onto the audio, checks
`file_sha256_before`, and moves the track back to its original name. `diff` prints
nothing: every MP3 is byte-identical again, under its original file name. Had another
file in the folder held the same audio, undo would refuse that track rather than guess.

## Library Sweep Check

To verify library-wide read-only scanning via `tagsmith sweep`:

```bash
python tagsmith.py sweep --library "$SCRATCH/library" --mode scan \
  --rules samples/rules.toml
```

Exit code `0`. Besides the field and character tables, "Consistency checks" counts each
check's findings across the library, the folder notice included under `filenames` with
the `report` action.
