# `tagsmith sweep` Sample

Hand-verification rules sample for `sweep.py`.

## Usage

Point `--library` at a scratch copy of a `<library>/<Artist>/<Album>` directory and run:

```bash
python ../sweep.py --library /path/to/library-copy --mode scan --rules rules.toml
python ../sweep.py --library /path/to/library-copy --mode apply --rules rules.toml --dry-run
python ../sweep.py --library /path/to/library-copy --mode apply --rules rules.toml
python ../sweep.py --library /path/to/library-copy --mode accept --dry-run
```
