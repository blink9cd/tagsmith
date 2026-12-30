"""Local audio probing and MusicBrainz ID consistency checks for `identify_kit`.

Entry point assumptions: pure library requiring `mutagen` (`mutagen.File` and
`mutagen.id3.ID3`). Never writes to audio files.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Final

import mutagen
from ik_models import TrackProbe
from mutagen.id3 import ID3, ID3NoHeaderError

#: Default audio file suffixes recognized when `extensions` is omitted.
DEFAULT_AUDIO_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {
        ".mp3",
        ".flac",
        ".m4a",
        ".alac",
        ".ogg",
        ".opus",
        ".wav",
        ".aiff",
        ".aif",
        ".aac",
        ".wma",
    }
)
#: Picard-compatible ID3 frame keys for existing MusicBrainz IDs.
_MB_UFID_KEY: Final[str] = "UFID:http://musicbrainz.org"
_MB_ALBUM_TXXX_KEY: Final[str] = "TXXX:MusicBrainz Album Id"


def _parse_int_tag(raw: str) -> int | None:
    """Parse the leading integer from tags such as ``'3/12'`` or ``'03'``."""
    head = raw.split("/", maxsplit=1)[0].strip()
    if head.isascii() and head.isdigit():
        return int(head)
    return None


def _first_tag(tags: object, key: str) -> str:
    """Return the first non-empty string value for *key* from a mutagen tag mapping."""
    if not hasattr(tags, "get"):
        return ""
    raw = tags.get(key)
    if isinstance(raw, list) and raw:
        return str(raw[0]).strip()
    if isinstance(raw, str):
        return raw.strip()
    return ""


def _read_id3_mbids(path: Path) -> tuple[str, str]:
    """Read `(mb_album_id, mb_recording_id)` from ID3 `TXXX`/`UFID` frames softly."""
    try:
        id3 = ID3(path)
    except (ID3NoHeaderError, OSError, mutagen.MutagenError):
        return "", ""
    album_id = ""
    txxx = id3.get(_MB_ALBUM_TXXX_KEY)
    txxx_text = getattr(txxx, "text", None)
    if isinstance(txxx_text, list) and txxx_text:
        album_id = str(txxx_text[0]).strip().lower()
    recording_id = ""
    ufid = id3.get(_MB_UFID_KEY)
    ufid_data = getattr(ufid, "data", None)
    if isinstance(ufid_data, bytes):
        recording_id = ufid_data.decode("ascii", errors="ignore").strip().lower()
    return album_id, recording_id


def _probe_audio_file(path: Path, rel_path: str) -> TrackProbe:
    """Read duration, basic tags, and existing MusicBrainz IDs from *path* softly."""
    try:
        audio = mutagen.File(path, easy=True)
    except Exception:
        return TrackProbe(path=rel_path)
    if audio is None:
        return TrackProbe(path=rel_path)

    info = getattr(audio, "info", None)
    raw_len = getattr(info, "length", None)
    duration = (
        float(raw_len)
        if isinstance(raw_len, (int, float))
        and not isinstance(raw_len, bool)
        and raw_len > 0
        else None
    )
    tags = getattr(audio, "tags", None)
    artist = _first_tag(tags, "albumartist") or _first_tag(tags, "artist")
    album = _first_tag(tags, "album")
    title = _first_tag(tags, "title")
    track_number = _parse_int_tag(_first_tag(tags, "tracknumber"))
    disc_number = _parse_int_tag(_first_tag(tags, "discnumber"))
    mb_album_id = _first_tag(tags, "musicbrainz_albumid").lower()
    mb_recording_id = _first_tag(tags, "musicbrainz_trackid").lower()
    if path.suffix.lower() == ".mp3" and (not mb_album_id or not mb_recording_id):
        id3_album_id, id3_rec_id = _read_id3_mbids(path)
        mb_album_id = mb_album_id or id3_album_id
        mb_recording_id = mb_recording_id or id3_rec_id
    return TrackProbe(
        path=rel_path,
        duration_seconds=duration,
        artist=artist,
        album=album,
        title=title,
        track_number=track_number,
        disc_number=disc_number,
        mb_album_id=mb_album_id,
        mb_recording_id=mb_recording_id,
    )


def probe_album(
    album_dir: Path, *, extensions: frozenset[str] | None = None
) -> list[TrackProbe]:
    """Discover and probe non-hidden audio files under *album_dir* in sorted order."""
    if not album_dir.exists():
        raise FileNotFoundError(f"album directory does not exist: {album_dir}")
    if not album_dir.is_dir():
        raise NotADirectoryError(f"album path is not a directory: {album_dir}")
    allowed = (
        DEFAULT_AUDIO_EXTENSIONS
        if extensions is None
        else frozenset(ext.lower() for ext in extensions)
    )
    probes: list[TrackProbe] = []
    for entry in sorted(album_dir.rglob("*")):
        rel = entry.relative_to(album_dir)
        if any(part.startswith(".") for part in rel.parts):
            continue
        if entry.is_file() and entry.suffix.lower() in allowed:
            probes.append(_probe_audio_file(entry, rel.as_posix()))
    return probes


def album_has_consistent_mbids(probes: Sequence[TrackProbe]) -> bool:
    """Return True when every probe carries a recording ID and one shared album ID."""
    if not probes:
        return False
    album_ids: set[str] = set()
    for probe in probes:
        alb_id = probe.mb_album_id.strip().lower()
        rec_id = probe.mb_recording_id.strip().lower()
        if not alb_id or not rec_id:
            return False
        album_ids.add(alb_id)
    return len(album_ids) == 1
