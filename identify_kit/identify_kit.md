# identify_kit

Shared AcoustID, `fpcalc`, and MusicBrainz release identification library for command-line
audio tools (such as `albumsmith` and `tagsmith`).

`identify_kit` is import-only (no CLI) and never writes to audio files. It builds on the
Python 3.12+ standard library, `mutagen` (`mutagen.File` and `mutagen.id3.ID3`), and two
sibling utilities (`bounded_run` and `bounded_fetch`).

## Public Facade

Import `identify_kit` from `identify_kit.py`. Importing the facade puts `src/` on
`sys.path` and resolves `bounded_run` and `bounded_fetch` via an upward search that works
in both monorepo (`utilities/<name>/`) and flattened export (`<root>/<name>/`) layouts.

Re-exported names in `__all__`:

- `ik_models`: frozen dataclasses with `to_dict()` / `from_dict()` JSON helpers
  (`TrackProbe`, `ReleaseTrack`, `ReleaseCandidate`, `IdentifyConfig`, `IdentifyResult`).
- `ik_parse`: pure MusicBrainz JSON parsing helpers (`format_artist_credit`,
  `extract_primary_artist`, `extract_top_genre`, `extract_release_group`,
  `ms_to_seconds`, `parse_release_tracks`, `parse_release_object`,
  `VARIOUS_ARTISTS_MBID`).
- `ik_clients`: `MusicBrainzPacer`, `AcoustIdMatch`, `Fingerprint`,
  `IdentifyClientError`, `parse_mbid` (`# fuzz-target`), `run_fpcalc`,
  `lookup_acoustid`, `search_musicbrainz_releases`, and `fetch_musicbrainz_release`.
- `ik_ranker`: deterministic `[0.0, 1.0]` candidate ranking (`rank_candidates`) and
  threshold/margin selection (`choose_auto_pick`).
- `ik_probe`: read-only directory probing (`probe_album`, reading ID3
  `UFID:http://musicbrainz.org` and `TXXX:MusicBrainz Album Id` frames on MP3s as well as
  easy MusicBrainz keys) and `album_has_consistent_mbids`.
- `identify_album`: end-to-end orchestrator returning `IdentifyResult`.
- Constants: `MAX_HYDRATE_CANDIDATES = 5`, `REASON_NO_API_KEY`, `REASON_NO_FPCALC`.

## Discovery and Rate Limiting

1. **AcoustID release discovery:** `lookup_acoustid` requests
   `meta=recordings+releaseids` literally in the query string and collects both recording
   IDs and canonical MusicBrainz release IDs. Error messages never echo the API key or
   full URL.
2. **Candidate merging:** `identify_album` merges the top 5 AcoustID-discovered MBIDs
   (ordered by track-vote frequency) with MBIDs from `search_musicbrainz_releases`
   (falling back to `Artist - Album` or `<Artist>/<Album>` folder names when audio
   `artist`/`album` tags are empty), deduplicating and capping total hydrated releases at
   `MAX_HYDRATE_CANDIDATES = 5`.
3. **Picard-compatible metadata:** `fetch_musicbrainz_release` queries
   `?fmt=json&inc=recordings+artist-credits+media+release-groups+genres`, selects the top
   genre by `(-count, name.lower())` (falling back to release-group genres when release
   genres are absent), populates release-group, album-artist, artist sort-name, and
   track-level IDs, and sets `is_compilation` when `release-group.secondary-types`
   contains `"Compilation"` or the album artist MBID equals Various Artists
   (`89ad4ac3-39f7-470e-963a-56509c546377`).
4. **Rate limiting and retries:** `MusicBrainzPacer` enforces a 1.0 s minimum monotonic
   spacing across calls and albums when shared by the caller. Transient HTTP 429 and 503
   responses retry up to 3 total attempts using clamped `Retry-After` (1.0–10.0 s) or
   escalating backoff (1.5 s, 3.0 s).
5. **Graceful degradation:** Missing API keys or missing `fpcalc` (via `which_fn` or
   `FileNotFoundError`) degrade cleanly to tag/folder search and record
   `degraded_reason`.

## Testing Seams

All external interactions (`run_fn`, `fetch_fn`, `sleep_fn`, `clock_fn`, `which_fn`) are
injectable callables, so the full test suite runs offline and deterministically on
Windows and macOS:

```bash
python test_identify_kit.py
```
