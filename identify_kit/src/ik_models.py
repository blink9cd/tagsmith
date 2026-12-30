"""Frozen data models and JSON helpers for `identify_kit`.

Entry point assumptions: pure standard-library dataclasses; no I/O or shared-library
bootstrap required.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass


def _req_str(data: Mapping[str, object], key: str) -> str:
    """Return required string field *key* from *data*, or raise `ValueError`."""
    raw = data.get(key)
    if not isinstance(raw, str):
        raise ValueError(f"field {key!r} must be a string")
    return raw


def _opt_str(data: Mapping[str, object], key: str, default: str = "") -> str:
    """Return optional string field *key* from *data*, defaulting to *default*."""
    raw = data.get(key, default)
    if not isinstance(raw, str):
        raise ValueError(f"field {key!r} must be a string")
    return raw


def _opt_nullable_str(data: Mapping[str, object], key: str) -> str | None:
    """Return optional nullable string field *key* from *data*."""
    raw = data.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValueError(f"field {key!r} must be a string or null")
    return raw


def _req_int(data: Mapping[str, object], key: str) -> int:
    """Return required integer field *key* from *data* (rejecting booleans)."""
    raw = data.get(key)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"field {key!r} must be an integer")
    return raw


def _opt_int(data: Mapping[str, object], key: str, default: int = 0) -> int:
    """Return optional integer field *key* from *data* (rejecting booleans)."""
    raw = data.get(key, default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"field {key!r} must be an integer")
    return raw


def _opt_nullable_int(data: Mapping[str, object], key: str) -> int | None:
    """Return optional nullable integer field *key* from *data*."""
    raw = data.get(key)
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"field {key!r} must be an integer or null")
    return raw


def _opt_bool(data: Mapping[str, object], key: str, default: bool = False) -> bool:
    """Return optional boolean field *key* from *data*."""
    raw = data.get(key, default)
    if not isinstance(raw, bool):
        raise ValueError(f"field {key!r} must be a boolean")
    return raw


def _opt_float(data: Mapping[str, object], key: str, default: float = 0.0) -> float:
    """Return optional finite numeric field *key* from *data* as float."""
    raw = data.get(key, default)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"field {key!r} must be a number")
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"field {key!r} must be a finite number")
    return value


def _opt_nullable_float(data: Mapping[str, object], key: str) -> float | None:
    """Return optional nullable finite numeric field *key* from *data* as float."""
    raw = data.get(key)
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ValueError(f"field {key!r} must be a number or null")
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"field {key!r} must be a finite number or null")
    return value


def _str_tuple(data: Mapping[str, object], key: str) -> tuple[str, ...]:
    """Return an optional list of strings from *data* as a tuple."""
    raw = data.get(key, [])
    if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
        raise ValueError(f"field {key!r} must be a list of strings")
    return tuple(raw)


@dataclass(frozen=True)
class TrackProbe:
    """Metadata, duration, and existing MusicBrainz IDs probed from one audio file."""

    path: str
    duration_seconds: float | None = None
    artist: str = ""
    album: str = ""
    title: str = ""
    track_number: int | None = None
    disc_number: int | None = None
    mb_album_id: str = ""
    mb_recording_id: str = ""

    def to_dict(self) -> dict[str, object]:
        """Serialize this probe to a JSON-compatible dictionary."""
        return {
            "path": self.path,
            "duration_seconds": self.duration_seconds,
            "artist": self.artist,
            "album": self.album,
            "title": self.title,
            "track_number": self.track_number,
            "disc_number": self.disc_number,
            "mb_album_id": self.mb_album_id,
            "mb_recording_id": self.mb_recording_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> TrackProbe:
        """Deserialize a `TrackProbe` from a JSON mapping."""
        return cls(
            path=_req_str(data, "path"),
            duration_seconds=_opt_nullable_float(data, "duration_seconds"),
            artist=_opt_str(data, "artist"),
            album=_opt_str(data, "album"),
            title=_opt_str(data, "title"),
            track_number=_opt_nullable_int(data, "track_number"),
            disc_number=_opt_nullable_int(data, "disc_number"),
            mb_album_id=_opt_str(data, "mb_album_id"),
            mb_recording_id=_opt_str(data, "mb_recording_id"),
        )


@dataclass(frozen=True)
class ReleaseTrack:
    """One track on a MusicBrainz release medium, including Picard MBIDs."""

    position: int
    disc_number: int
    title: str
    artist: str
    duration_seconds: float | None = None
    recording_id: str = ""
    track_id: str = ""
    artist_id: str = ""
    artist_sort: str = ""

    def to_dict(self) -> dict[str, object]:
        """Serialize this track to a JSON-compatible dictionary."""
        return {
            "position": self.position,
            "disc_number": self.disc_number,
            "title": self.title,
            "artist": self.artist,
            "duration_seconds": self.duration_seconds,
            "recording_id": self.recording_id,
            "track_id": self.track_id,
            "artist_id": self.artist_id,
            "artist_sort": self.artist_sort,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ReleaseTrack:
        """Deserialize a `ReleaseTrack` from a JSON mapping."""
        return cls(
            position=_req_int(data, "position"),
            disc_number=_req_int(data, "disc_number"),
            title=_req_str(data, "title"),
            artist=_req_str(data, "artist"),
            duration_seconds=_opt_nullable_float(data, "duration_seconds"),
            recording_id=_opt_str(data, "recording_id"),
            track_id=_opt_str(data, "track_id"),
            artist_id=_opt_str(data, "artist_id"),
            artist_sort=_opt_str(data, "artist_sort"),
        )


@dataclass(frozen=True)
class ReleaseCandidate:
    """A candidate MusicBrainz release with Picard MBIDs, top genre, and ranking."""

    mbid: str
    title: str
    artist: str
    date: str = ""
    country: str = ""
    media_format: str = ""
    status: str = ""
    track_count: int = 0
    disc_count: int = 1
    tracks: tuple[ReleaseTrack, ...] = ()
    score: float = 0.0
    reasons: tuple[str, ...] = ()
    release_group_id: str = ""
    artist_id: str = ""
    album_artist_id: str = ""
    album_artist_sort: str = ""
    genre: str = ""
    is_compilation: bool = False

    def to_dict(self) -> dict[str, object]:
        """Serialize this candidate to a JSON-compatible dictionary."""
        return {
            "mbid": self.mbid,
            "title": self.title,
            "artist": self.artist,
            "date": self.date,
            "country": self.country,
            "media_format": self.media_format,
            "status": self.status,
            "track_count": self.track_count,
            "disc_count": self.disc_count,
            "tracks": [track.to_dict() for track in self.tracks],
            "score": self.score,
            "reasons": list(self.reasons),
            "release_group_id": self.release_group_id,
            "artist_id": self.artist_id,
            "album_artist_id": self.album_artist_id,
            "album_artist_sort": self.album_artist_sort,
            "genre": self.genre,
            "is_compilation": self.is_compilation,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> ReleaseCandidate:
        """Deserialize a `ReleaseCandidate` from a JSON mapping."""
        raw_tracks = data.get("tracks", [])
        if not isinstance(raw_tracks, list) or not all(
            isinstance(item, Mapping) for item in raw_tracks
        ):
            raise ValueError("field 'tracks' must be a list of objects")
        return cls(
            mbid=_req_str(data, "mbid"),
            title=_req_str(data, "title"),
            artist=_req_str(data, "artist"),
            date=_opt_str(data, "date"),
            country=_opt_str(data, "country"),
            media_format=_opt_str(data, "media_format"),
            status=_opt_str(data, "status"),
            track_count=_opt_int(data, "track_count", 0),
            disc_count=_opt_int(data, "disc_count", 1),
            tracks=tuple(ReleaseTrack.from_dict(item) for item in raw_tracks),
            score=_opt_float(data, "score", 0.0),
            reasons=_str_tuple(data, "reasons"),
            release_group_id=_opt_str(data, "release_group_id"),
            artist_id=_opt_str(data, "artist_id"),
            album_artist_id=_opt_str(data, "album_artist_id"),
            album_artist_sort=_opt_str(data, "album_artist_sort"),
            genre=_opt_str(data, "genre"),
            is_compilation=_opt_bool(data, "is_compilation", False),
        )


@dataclass(frozen=True)
class IdentifyConfig:
    """Candidate auto-pick thresholds and release tie-break preferences."""

    auto_pick_min_score: float = 0.85
    auto_pick_margin: float = 0.10
    preferred_countries: tuple[str, ...] = ()
    preferred_formats: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize this configuration to a JSON-compatible dictionary."""
        return {
            "auto_pick_min_score": self.auto_pick_min_score,
            "auto_pick_margin": self.auto_pick_margin,
            "preferred_countries": list(self.preferred_countries),
            "preferred_formats": list(self.preferred_formats),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> IdentifyConfig:
        """Deserialize an `IdentifyConfig` from a JSON mapping."""
        return cls(
            auto_pick_min_score=_opt_float(data, "auto_pick_min_score", 0.85),
            auto_pick_margin=_opt_float(data, "auto_pick_margin", 0.10),
            preferred_countries=_str_tuple(data, "preferred_countries"),
            preferred_formats=_str_tuple(data, "preferred_formats"),
        )


@dataclass(frozen=True)
class IdentifyResult:
    """Complete output of album identification."""

    probes: tuple[TrackProbe, ...]
    candidates: tuple[ReleaseCandidate, ...]
    auto_pick: ReleaseCandidate | None = None
    degraded_reason: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize this result to a JSON-compatible dictionary."""
        return {
            "probes": [probe.to_dict() for probe in self.probes],
            "candidates": [cand.to_dict() for cand in self.candidates],
            "auto_pick": None if self.auto_pick is None else self.auto_pick.to_dict(),
            "degraded_reason": self.degraded_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> IdentifyResult:
        """Deserialize an `IdentifyResult` from a JSON mapping."""
        raw_probes = data.get("probes", [])
        if not isinstance(raw_probes, list) or not all(
            isinstance(item, Mapping) for item in raw_probes
        ):
            raise ValueError("field 'probes' must be a list of objects")
        raw_cands = data.get("candidates", [])
        if not isinstance(raw_cands, list) or not all(
            isinstance(item, Mapping) for item in raw_cands
        ):
            raise ValueError("field 'candidates' must be a list of objects")
        raw_pick = data.get("auto_pick")
        if raw_pick is not None and not isinstance(raw_pick, Mapping):
            raise ValueError("field 'auto_pick' must be an object or null")
        return cls(
            probes=tuple(TrackProbe.from_dict(item) for item in raw_probes),
            candidates=tuple(ReleaseCandidate.from_dict(item) for item in raw_cands),
            auto_pick=(
                None if raw_pick is None else ReleaseCandidate.from_dict(raw_pick)
            ),
            degraded_reason=_opt_nullable_str(data, "degraded_reason"),
        )
