# `tagsmith identify` Samples

Hand-verification workflow against a disposable copy of an MP3 album folder:

```bash
python ../identify.py --album "/path/to/scratch/Album" --mode scan
python ../identify.py --album "/path/to/scratch/Album" --mode find --mbid "<release-uuid>"
python ../identify.py --album "/path/to/scratch/Album" --mode apply --dry-run
python ../identify.py --album "/path/to/scratch/Album" --mode apply
python ../identify.py --album "/path/to/scratch/Album" --mode undo
python ../identify.py --album "/path/to/scratch/Album" --mode prune
python ../identify.py --album "/path/to/scratch/Album" --mode accept
```

- `scan` runs offline and read-only, reporting durations and whether MusicBrainz IDs
  are already consistent across all tracks.
- `find` writes `.tagsmith-identify/.proposal/proposal.json` with ranked candidates and
  per-track before/after diffs (`--dismiss` removes it offline).
- `apply` refuses cleanly on track count mismatch, upgrades tags to ID3v2.4, preserves
  audio frames and APEv2/ID3v1 tails verbatim, and removes `.proposal/` on success.
- `undo` restores every unmodified track byte for byte (refusing when a newer
  `.tagsmith/`, `.tagsmith-art/`, or `.tagsmith-health/genres/` run is still pending).
