# `tagsmith album` Sample

Hand-verification rules sample for `album.py`.

## Usage

Copy or point `--album` at a scratch copy of an album directory and run:

```bash
python ../album.py --album /path/to/album-copy --mode scan --rules rules.toml
python ../album.py --album /path/to/album-copy --mode apply --rules rules.toml --dry-run
python ../album.py --album /path/to/album-copy --mode apply --rules rules.toml
python ../album.py --album /path/to/album-copy --mode undo
```
