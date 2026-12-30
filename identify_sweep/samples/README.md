# `tagsmith identify-sweep` Sample

Hand-verification walk-through for `identify_sweep.py` using a temporary library and
isolated `XDG_STATE_HOME` so no real music or user state is touched.

## Scan (offline)

```bash
LIB=/path/to/scratch/Music
XDG_STATE_HOME=/path/to/scratch/state python ../identify_sweep.py --library "$LIB" --mode scan
```

Reports albums with consistent MusicBrainz IDs, albums missing or carrying inconsistent
MBIDs, and albums holding pending `.tagsmith-identify/.proposal/proposal.json` files.

## Find (online, paced across albums)

```bash
XDG_STATE_HOME=/path/to/scratch/state python ../identify_sweep.py --library "$LIB" --mode find --limit 3
```

Queries AcoustID (when `fpcalc` and `acoustid_api_key` are configured) or MusicBrainz
release search through a single shared `MusicBrainzPacer` (1.0 s minimum spacing across
albums) and saves proposals under each album's `.tagsmith-identify/.proposal/`.

## Apply (offline, opt-in required)

```bash
XDG_STATE_HOME=/path/to/scratch/state python ../identify_sweep.py --library "$LIB" --mode apply --auto-apply --dry-run
XDG_STATE_HOME=/path/to/scratch/state python ../identify_sweep.py --library "$LIB" --mode apply --auto-apply
```

Omitting `--auto-apply` (when `[identify].auto_apply` is not `true` in `rules.toml`)
exits with code `2`. Clear winners (`auto_pick_mbid` non-null) are applied offline;
ambiguous proposals stay untouched for review via `tagsmith identify --album <dir>`.

## Accept

```bash
XDG_STATE_HOME=/path/to/scratch/state python ../identify_sweep.py --library "$LIB" --mode accept --dry-run
```
