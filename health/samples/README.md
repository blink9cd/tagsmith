# `tagsmith health` Sample

Hand-verification sample for `health.py`: builds a synthetic album with unmapped and
near-duplicate genres plus a companion `rules.toml`, using silent MP3 frames and invented
names (no real recordings or personal data).

## Build and Run

```bash
python build_health_sample.py --output /path/to/scratch/health-sample
python ../health.py --album /path/to/scratch/health-sample/Album \
    --mode scan --check genres --rules /path/to/scratch/health-sample/rules.toml
python ../health.py --album /path/to/scratch/health-sample/Album \
    --mode apply --check genres --rules /path/to/scratch/health-sample/rules.toml --dry-run
python ../health.py --album /path/to/scratch/health-sample/Album \
    --mode apply --check genres --rules /path/to/scratch/health-sample/rules.toml
python ../health.py --album /path/to/scratch/health-sample/Album \
    --mode undo --check genres
```

## Expected Results

- `scan --check genres`: reports 2 genres (`'Pop Punk'` and `'Punk-Pop'`), flags
  `'Punk-Pop'` as non-canonical and near-duplicate of `'Pop Punk'`, and ends with:
  `albums 1 · corrupt 0 · fake320 0 · gain 0 · duplicates 0 · genres 2 · unmapped 1 · errors 0`
- `apply --check genres`: rewrites track 1 from `'Punk-Pop'` to `'Pop Punk'` and ends with:
  `changed 1 · unchanged 1 · errors 0`
- `undo --check genres`: restores track 1 byte for byte and ends with:
  `undone 1 · unchanged 0 · errors 0`
