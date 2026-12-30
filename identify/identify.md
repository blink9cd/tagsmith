# `tagsmith identify`

Per-album MusicBrainz release identification, proposal diff preview, safe ID3v2.4
metadata application, and byte-for-byte lossless undo.

## Options

| Option | Required | Default | Description |
| --- | --- | --- | --- |
| `--album` | Yes | - | Album folder to inspect or modify; every MP3 under it is a track. |
| `--mode` | No | `scan` | `scan`, `find`, `apply`, `undo`, `prune`, or `accept`. |
| `--rules` | No | XDG default | `scan`, `find`, and `apply` only: path to `rules.toml`; defaults to `$XDG_CONFIG_HOME/tagsmith/rules.toml` or built-in defaults. |
| `--sources` | No | beside `--rules`, else XDG default | `find` only: path to mode-`0600` `sources.toml` holding `acoustid_api_key`; falls back to `$XDG_CONFIG_HOME/albumsmith/secrets.toml`. |
| `--candidate` | No | none | `apply` only: 0-based index into `.tagsmith-identify/.proposal/proposal.json` candidates. |
| `--mbid` | No | none | `find` and `apply` only: explicit MusicBrainz release UUID or release URL. |
| `--dismiss` | No | off | `find` only: clear `.tagsmith-identify/.proposal/` without network access. |
| `--dry-run` | No | off | `apply`, `prune`, and `accept` only: preview actions without modifying disk. |
| `--run-id` | No | none | `undo` only: run ID inside `.tagsmith-identify/` to restore; newest when omitted. |
| `--pending` | No | off | `undo` only: undo the newest identify run not fully undone; refused with `--run-id`. |
| `--changed-list` | No | none | `apply` and `undo` only: write absolute paths of changed MP3s (one per line); refused with `--dry-run`. |
| `--progress-lines` | No | off | `apply` and `undo` only: emit `backup: .tagsmith-identify/<run-id>/`, `track N of M`, and undo-state suffix fields on stdout; refused with `--json`. |
| `--json` | No | off | Emit the mode report as structured JSON on stdout. |

## Modes

- `scan` (default, offline, read-only): probes MP3 tracks, reports durations and tags,
  and checks whether consistent MusicBrainz IDs are already present.
- `find`: runs `fpcalc`/AcoustID (when `fpcalc` and a mode-`0600` `acoustid_api_key` are
  configured) plus MusicBrainz search (or fetches `--mbid`), ranks up to 5 candidates,
  computes per-track before/after diffs for the pre-selected top candidate (`selected_index = 0`),
  and saves `.tagsmith-identify/.proposal/proposal.json` atomically. Passing `--dismiss`
  clears `.proposal/` without network access.
- `apply`: resolves the target release from `--mbid`, `--candidate <index>`, or
  `proposal.selected_index`. Refuses cleanly if the album track count does not match
  the release track count, leaving zero files modified and creating no run folder.
  Otherwise backs up raw ID3v2 head and APEv2/ID3v1 tail bytes under
  `.tagsmith-identify/<run-id>/tags/`, writes ID3v2.4 frames (`TIT2`, `TPE1`, `TPE2`,
  `TALB`, `TRCK`, `TPOS`, `TDRC`, `TCMP`, `TSOP`, `TSO2`, `TCON` per `genre_policy`,
  and Picard MBID frames when `write_musicbrainz_ids = true`), preserves audio bytes and
  raw APEv2/ID3v1 tails (including MP3Gain/ReplayGain tags) verbatim, verifies
  `audio_sha256`, writes `track-hashes.json` and `manifest.json`, removes `.proposal/`
  on success, and renames tracks in place only when `[consistency].rename_tracks = true`
  (never creating or moving folders).
- `undo`: acquires `.tagsmith/lock`, refuses if a newer pending run exists in
  `.tagsmith/`, `.tagsmith-art/`, or `.tagsmith-health/genres/`, leaves tracks edited
  since the run alone, restores unmodified tracks byte for byte, and moves renamed tracks
  back to their original names.
- `prune`: removes undone or unfinished run folders inside `.tagsmith-identify/` while
  preserving `.proposal/`.
- `accept`: archives run manifests and removes `.tagsmith-identify/` (discarding any
  pending `.proposal/`).

## Configuration

`rules.toml` optional `[identify]` table:

```toml
[identify]
auto_pick_min_score = 0.85
auto_pick_margin = 0.10
preferred_countries = []
preferred_formats = []
genre_policy = "keep_existing" # or "musicbrainz"
write_musicbrainz_ids = true
auto_apply = false
```

`acoustid_api_key` is read from TagSmith's mode-`0600` `sources.toml` (checked via
`fstat` on POSIX), falling back to `$XDG_CONFIG_HOME/albumsmith/secrets.toml` (or
`~/.config/albumsmith/secrets.toml`) with the same mode check. It is never accepted on
the CLI or inside `rules.toml`, and never echoed in errors.

## Exit codes

- `0`: success
- `1`: track-level errors during apply, undo, prune, or accept
- `2`: invalid arguments, config error, missing proposal, track count mismatch, peer
  run newer refusal, or network/client error
- `3`: report or changed-list write failure
- `130`: interrupted
