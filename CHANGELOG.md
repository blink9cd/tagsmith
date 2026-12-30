# Changelog

All notable changes to tagsmith are documented in this file.

## 0.1.0 - 2026-12-29

Initial standalone release of tagsmith:

- `tagsmith album`: inspect, normalize, back up, undo, prune, and accept one album's MP3 ID3 tags.
- `tagsmith sweep`: read-only library scan, resumable apply sweep, and library-wide backup acceptance.
- `tagsmith art` and `tagsmith art-sweep`: cover art inspection, lossless metadata stripping, resizing/squaring, online cover search, and undo.
- `tagsmith fix`: combined tag + art fixes, cover search, and crop previews for one album.
- `tagsmith health`: audio integrity, fake-320 detection, MP3Gain loudness, duplicate detection, and reversible genre rewrites.
- `tagsmith identify` and `tagsmith identify-sweep`: AcoustID/MusicBrainz album identification, diff preview, and lossless ID3v2.4 tag application with undo.
- `dock/dock.py`: macOS Finder Quick Action and Dock app wrapper.
