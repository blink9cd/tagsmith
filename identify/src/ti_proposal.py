"""Proposal model, track alignment, per-track diffs, and atomic `.proposal/` storage.

Stores the ranked MusicBrainz candidates and computed per-track before/after diffs at
``<album>/.tagsmith-identify/.proposal/proposal.json`` using `atomic_write`, and
defines `IDENTIFY_LAYOUT` so prune, accept, and apply agree on `.proposal/`.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import ti_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ak_errors
import ak_files
import ak_manifest_fields
import ak_run_folders
import atomic_write
import ik_models
import ik_probe
import ts_layout
from ak_album import discover_tracks
from mutagen import MutagenError
from mutagen.id3 import ID3, ID3NoHeaderError
from ti_config import GenrePolicy
from ts_errors import ConfigError

#: Run folder name under an album for `tagsmith identify`.
IDENTIFY_RUN_FOLDER: Final = ts_layout.IDENTIFY_RUN_FOLDER_NAME
#: Pending proposal subfolder inside `.tagsmith-identify/`.
PROPOSAL_DIR: Final = ".proposal"
#: JSON proposal record filename inside `.proposal/`.
PROPOSAL_RECORD: Final = "proposal.json"
#: Supported proposal JSON schema version.
PROPOSAL_SCHEMA: Final = 1
#: Maximum accepted `proposal.json` byte size when reading.
MAX_PROPOSAL_BYTES: Final = 2 * 1024 * 1024
_GENERIC_COMPILATION_ARTIST: Final = "various artists"
_DEFAULT_COMPILATION_ARTIST: Final = "Various Artists"

#: Identify half's `ToolLayout`: its own runs, shared `.tagsmith/lock`, ignoring `.proposal/`.
IDENTIFY_LAYOUT: Final = dataclasses.replace(
    ts_layout.IDENTIFY_PEER_LAYOUT, ignored_entries=frozenset({PROPOSAL_DIR})
)


def proposal_dir(album: Path) -> Path:
    """Return *album*'s pending identify proposal folder (which may not exist)."""
    return album / IDENTIFY_RUN_FOLDER / PROPOSAL_DIR


def _req_str(data: Mapping[str, object], key: str) -> str:
    """Return required string field *key* from *data*, raising `ValueError` otherwise."""
    raw = data.get(key)
    if not isinstance(raw, str):
        raise ValueError(f"field {key!r} must be a string")
    return raw


def _req_mapping_list(
    data: Mapping[str, object], key: str
) -> list[Mapping[str, object]]:
    """Return *key* from *data* as a list of mappings (default empty), or raise."""
    raw = data.get(key, [])
    if not (isinstance(raw, list) and all(isinstance(item, Mapping) for item in raw)):
        raise ValueError(f"{key} must be a list of objects")
    return raw


@dataclass(frozen=True)
class TrackDiff:
    """Before/after core metadata preview for one aligned track."""

    path: str
    title_before: str
    title_after: str
    artist_before: str
    artist_after: str
    album_before: str
    album_after: str
    track_number_before: str
    track_number_after: str
    disc_number_before: str
    disc_number_after: str
    date_before: str
    date_after: str
    genre_before: str
    genre_after: str
    extra_fields: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize this diff to a JSON-compatible dictionary."""
        raw: dict[str, object] = dataclasses.asdict(self)
        raw["extra_fields"] = list(self.extra_fields)
        return raw

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> TrackDiff:
        """Deserialize a `TrackDiff` from a JSON mapping."""
        raw_extra = data.get("extra_fields", ())
        if not isinstance(raw_extra, (list, tuple)) or not all(
            isinstance(item, str) for item in raw_extra
        ):
            raise ValueError("field 'extra_fields' must be a list of strings")
        fields = {
            f.name: _req_str(data, f.name)
            for f in dataclasses.fields(cls)
            if f.name != "extra_fields"
        }
        return cls(**fields, extra_fields=tuple(raw_extra))


@dataclass(frozen=True)
class IdentifyProposal:
    """Persisted `find` result with pre-selected candidate index and per-track diffs."""

    schema: int = PROPOSAL_SCHEMA
    selected_index: int = 0
    auto_pick_mbid: str | None = None
    degraded_reason: str | None = None
    candidates: tuple[ik_models.ReleaseCandidate, ...] = ()
    probes: tuple[ik_models.TrackProbe, ...] = ()
    diffs: tuple[TrackDiff, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize this proposal to a JSON-compatible dictionary."""
        return {
            "schema": self.schema,
            "selected_index": self.selected_index,
            "auto_pick_mbid": self.auto_pick_mbid,
            "degraded_reason": self.degraded_reason,
            "candidates": [cand.to_dict() for cand in self.candidates],
            "probes": [probe.to_dict() for probe in self.probes],
            "diffs": [diff.to_dict() for diff in self.diffs],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> IdentifyProposal:
        """Deserialize and validate an `IdentifyProposal` from a JSON mapping."""
        schema = data.get("schema")
        if type(schema) is not int or schema != PROPOSAL_SCHEMA:
            raise ValueError(f"unsupported proposal schema: {schema!r}")
        selected_index = data.get("selected_index", 0)
        if type(selected_index) is not int or selected_index < 0:
            raise ValueError("selected_index must be a non-negative integer")
        auto_pick_mbid = data.get("auto_pick_mbid")
        if auto_pick_mbid is not None and not isinstance(auto_pick_mbid, str):
            raise ValueError("auto_pick_mbid must be a string or null")
        degraded_reason = data.get("degraded_reason")
        if degraded_reason is not None and not isinstance(degraded_reason, str):
            raise ValueError("degraded_reason must be a string or null")
        cands = tuple(
            ik_models.ReleaseCandidate.from_dict(item)
            for item in _req_mapping_list(data, "candidates")
        )
        probes = tuple(
            ik_models.TrackProbe.from_dict(item)
            for item in _req_mapping_list(data, "probes")
        )
        diffs = tuple(
            TrackDiff.from_dict(item) for item in _req_mapping_list(data, "diffs")
        )
        try:
            for idx, probe in enumerate(probes):
                ak_manifest_fields.relative_path(probe.path, f"probes[{idx}].path")
            for idx, diff in enumerate(diffs):
                ak_manifest_fields.relative_path(diff.path, f"diffs[{idx}].path")
        except ak_errors.ManifestSchemaError as err:
            raise ValueError(str(err)) from err
        return cls(
            schema,
            selected_index,
            auto_pick_mbid,
            degraded_reason,
            cands,
            probes,
            diffs,
        )


def disc_track_totals(release: ik_models.ReleaseCandidate) -> dict[int, int]:
    """Return track count per disc number across *release.tracks*."""
    counts = Counter(track.disc_number for track in release.tracks)
    return dict(counts)


def release_disc_count(release: ik_models.ReleaseCandidate) -> int:
    """Return the effective positive disc count for *release*."""
    highest = max((track.disc_number for track in release.tracks), default=1)
    return max(1, release.disc_count, highest)


def resolve_genre(existing: str, release_genre: str, genre_policy: GenrePolicy) -> str:
    """Choose the resulting `TCON` text from *existing*, *release_genre*, and policy."""
    if genre_policy == "musicbrainz":
        return release_genre if release_genre.strip() else existing
    return existing if existing.strip() else release_genre


def align_tracks(
    probes: Sequence[ik_models.TrackProbe],
    release: ik_models.ReleaseCandidate,
) -> list[tuple[ik_models.TrackProbe, ik_models.ReleaseTrack]] | None:
    """Align *probes* with *release.tracks*, returning `None` on track count mismatch."""
    if len(probes) != len(release.tracks):
        return None
    ordered_tracks = sorted(
        release.tracks, key=lambda track: (track.disc_number, track.position)
    )
    release_by_key = {(t.disc_number, t.position): t for t in ordered_tracks}
    if len(release_by_key) == len(ordered_tracks) and all(
        probe.track_number is not None and probe.track_number >= 1 for probe in probes
    ):
        probe_by_key: dict[tuple[int, int], ik_models.TrackProbe] = {}
        for probe in probes:
            assert probe.track_number is not None  # checked above
            disc = (
                probe.disc_number
                if probe.disc_number is not None and probe.disc_number >= 1
                else 1
            )
            probe_by_key[(disc, probe.track_number)] = probe
        if set(probe_by_key) == set(release_by_key):
            return [
                (probe_by_key[(t.disc_number, t.position)], t) for t in ordered_tracks
            ]
    ordered_probes = sorted(probes, key=lambda probe: probe.path)
    return list(zip(ordered_probes, ordered_tracks, strict=True))


def _frame_text(id3: ID3, frame_id: str) -> str:
    """Return the first non-empty text value of *frame_id*, or empty string."""
    frames = id3.getall(frame_id)
    if not frames:
        return ""
    text = getattr(frames[0], "text", None)
    if isinstance(text, list) and text:
        return str(text[0]).strip()
    return ""


def _tcon_text(id3: ID3) -> str:
    """Return all stripped non-empty `TCON` entries in *id3*, joined with ``'; '``."""
    values = [
        cleaned
        for frame in id3.getall("TCON")
        for item in getattr(frame, "text", ())
        if (cleaned := str(item).strip())
    ]
    return "; ".join(values)


def read_current_tag_values(path: Path) -> dict[str, str]:
    """Read core ID3 text values from *path* softly for diff preview."""
    try:
        id3 = ID3(path, translate=False, load_v1=False)
    except (ID3NoHeaderError, OSError, MutagenError):
        return {}
    return {
        "title": _frame_text(id3, "TIT2"),
        "artist": _frame_text(id3, "TPE1"),
        "album": _frame_text(id3, "TALB"),
        "track_number": _frame_text(id3, "TRCK"),
        "disc_number": _frame_text(id3, "TPOS"),
        "date": _frame_text(id3, "TDRC") or _frame_text(id3, "TYER"),
        "genre": _tcon_text(id3),
    }


def _leading_int(raw: str) -> int | None:
    """Parse the leading positive integer from tags like ``'1/2'`` or ``'02'``."""
    head = raw.split("/", maxsplit=1)[0].strip()
    return int(head) if head.isascii() and head.isdigit() else None


def probe_mp3_album(
    album_dir: Path, *, allowed_paths: frozenset[str] | None = None
) -> list[ik_models.TrackProbe]:
    """Probe discovered MP3s only, falling back to raw ID3 tags if MPEG sync fails.

    Uses `allowed_paths` (from `ak_album.discover_tracks`) when supplied, or calls
    `discover_tracks` directly, so symlinks, junctions, and ignored entries are never
    opened. Short or synthetic MP3s where `mutagen.File(..., easy=True)` raises
    `HeaderNotFoundError` are filled from `read_current_tag_values`.
    """
    if allowed_paths is None:
        discovered = discover_tracks(album_dir, IDENTIFY_LAYOUT).tracks
        rel_paths = sorted(p.relative_to(album_dir).as_posix() for p in discovered)
    else:
        rel_paths = sorted(allowed_paths)
    enriched: list[ik_models.TrackProbe] = []
    for rel in rel_paths:
        probe = ik_probe._probe_audio_file(album_dir / rel, rel)
        if probe.track_number is not None or probe.title or probe.artist or probe.album:
            enriched.append(probe)
            continue
        current = read_current_tag_values(album_dir / probe.path)
        if not current:
            enriched.append(probe)
            continue
        enriched.append(
            dataclasses.replace(
                probe,
                artist=current.get("artist", ""),
                album=current.get("album", ""),
                title=current.get("title", ""),
                track_number=_leading_int(current.get("track_number", "")),
                disc_number=_leading_int(current.get("disc_number", "")),
            )
        )
    return enriched


def _extra_fields_for(
    release: ik_models.ReleaseCandidate,
    track: ik_models.ReleaseTrack,
    *,
    write_musicbrainz_ids: bool = True,
    compilation_artist: str = _DEFAULT_COMPILATION_ARTIST,
) -> tuple[str, ...]:
    """Summarize non-core frames written by `ti_frames` for diff preview."""
    release_artist = release.artist.strip()
    if release.is_compilation and (
        not release_artist or release_artist.casefold() == _GENERIC_COMPILATION_ARTIST
    ):
        album_artist = compilation_artist
    else:
        album_artist = release_artist or track.artist
    entries: list[str] = []
    for label, value in (
        ("TPE2", album_artist),
        ("TCMP", "1" if release.is_compilation else ""),
        ("TSOP", track.artist_sort),
        ("TSO2", release.album_artist_sort),
    ):
        if value:
            entries.append(f"{label}: {value}")
    if write_musicbrainz_ids:
        mb_fields = (
            ("UFID:http://musicbrainz.org", track.recording_id),
            ("TXXX:MusicBrainz Album Id", release.mbid),
            ("TXXX:MusicBrainz Artist Id", track.artist_id or release.artist_id),
            (
                "TXXX:MusicBrainz Album Artist Id",
                release.album_artist_id or release.artist_id,
            ),
            ("TXXX:MusicBrainz Release Group Id", release.release_group_id),
            ("TXXX:MusicBrainz Release Track Id", track.track_id),
        )
        entries.extend(f"{label}: {val}" for label, val in mb_fields if val)
    return tuple(entries)


def compute_track_diffs(
    album_dir: Path,
    probes: Sequence[ik_models.TrackProbe],
    release: ik_models.ReleaseCandidate,
    *,
    genre_policy: GenrePolicy = "keep_existing",
    write_musicbrainz_ids: bool = True,
    compilation_artist: str = _DEFAULT_COMPILATION_ARTIST,
) -> tuple[TrackDiff, ...]:
    """Compute per-track before/after metadata diffs for *release* (empty on mismatch)."""
    pairs = align_tracks(probes, release)
    if pairs is None:
        return ()
    totals = disc_track_totals(release)
    disc_count = release_disc_count(release)
    diffs: list[TrackDiff] = []
    for probe, track in pairs:
        track_path = ak_files.inside_run_folder(album_dir, probe.path)
        current = read_current_tag_values(track_path)
        title_before = current.get("title") or probe.title
        artist_before = current.get("artist") or probe.artist
        album_before = current.get("album") or probe.album
        trck_before = current.get("track_number") or (
            "" if probe.track_number is None else str(probe.track_number)
        )
        tpos_before = current.get("disc_number") or (
            "" if probe.disc_number is None else str(probe.disc_number)
        )
        date_before = current.get("date", "")
        genre_before = current.get("genre", "")
        diffs.append(
            TrackDiff(
                path=probe.path,
                title_before=title_before,
                title_after=track.title,
                artist_before=artist_before,
                artist_after=track.artist or release.artist,
                album_before=album_before,
                album_after=release.title,
                track_number_before=trck_before,
                track_number_after=f"{track.position}/{totals[track.disc_number]}",
                disc_number_before=tpos_before,
                disc_number_after=f"{track.disc_number}/{disc_count}",
                date_before=date_before,
                date_after=release.date or date_before,
                genre_before=genre_before,
                genre_after=resolve_genre(genre_before, release.genre, genre_policy),
                extra_fields=_extra_fields_for(
                    release,
                    track,
                    write_musicbrainz_ids=write_musicbrainz_ids,
                    compilation_artist=compilation_artist,
                ),
            )
        )
    return tuple(diffs)


def build_proposal(
    album_dir: Path,
    result: ik_models.IdentifyResult,
    *,
    genre_policy: GenrePolicy = "keep_existing",
    write_musicbrainz_ids: bool = True,
    compilation_artist: str = _DEFAULT_COMPILATION_ARTIST,
    selected_index: int = 0,
) -> IdentifyProposal:
    """Build an `IdentifyProposal` from *result*, pre-selecting *selected_index* (0)."""
    chosen_index = selected_index if 0 <= selected_index < len(result.candidates) else 0
    diffs = (
        compute_track_diffs(
            album_dir,
            result.probes,
            result.candidates[chosen_index],
            genre_policy=genre_policy,
            write_musicbrainz_ids=write_musicbrainz_ids,
            compilation_artist=compilation_artist,
        )
        if result.candidates
        else ()
    )
    return IdentifyProposal(
        schema=PROPOSAL_SCHEMA,
        selected_index=chosen_index,
        auto_pick_mbid=None if result.auto_pick is None else result.auto_pick.mbid,
        degraded_reason=result.degraded_reason,
        candidates=result.candidates,
        probes=result.probes,
        diffs=diffs,
    )


def save_proposal(album_dir: Path, proposal: IdentifyProposal) -> Path:
    """Atomically persist *proposal* at ``<album>/.tagsmith-identify/.proposal/proposal.json``."""
    ak_run_folders.refuse_linked_run_folder(album_dir, IDENTIFY_LAYOUT)
    folder = proposal_dir(album_dir)
    if ak_run_folders.is_link_or_junction(folder):
        raise ConfigError(f"{folder} is a link or junction; refusing to write proposal")
    folder.mkdir(parents=True, exist_ok=True)
    record = folder / PROPOSAL_RECORD
    payload = (
        json.dumps(proposal.to_dict(), indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")
    atomic_write.replace_bytes(record, payload, mode=atomic_write.PRESERVE)
    ak_files.sync_folder(folder)
    return record


def load_proposal(album_dir: Path) -> IdentifyProposal | None:
    """Read and validate ``proposal.json`` from *album_dir*, or return `None` if absent."""
    ak_run_folders.refuse_linked_run_folder(album_dir, IDENTIFY_LAYOUT)
    record = proposal_dir(album_dir) / PROPOSAL_RECORD
    try:
        loaded = atomic_write.read_bytes_nofollow(record, max_bytes=MAX_PROPOSAL_BYTES)
    except FileNotFoundError:
        return None
    except (atomic_write.ReadRefused, OSError) as err:
        raise ConfigError(f"cannot read {PROPOSAL_RECORD}: {err}") from err
    try:
        raw = json.loads(loaded.data.decode("utf-8"))
        if not isinstance(raw, Mapping):
            raise ValueError("proposal root must be an object")
        return IdentifyProposal.from_dict(raw)
    except (UnicodeDecodeError, ValueError) as err:
        raise ConfigError(f"{PROPOSAL_RECORD} is malformed: {err}") from err


def clear_proposal(album_dir: Path) -> bool:
    """Remove ``<album>/.tagsmith-identify/.proposal/`` if present; return whether removed."""
    ak_run_folders.refuse_linked_run_folder(album_dir, IDENTIFY_LAYOUT)
    folder = proposal_dir(album_dir)
    if ak_run_folders.is_link_or_junction(folder):
        raise ConfigError(f"{folder} is a link or junction; refusing to clear proposal")
    if not folder.exists():
        return False
    shutil.rmtree(folder)
    ak_files.sync_folder(folder.parent)
    return True
