"""Queue loading, entry serialization, and soft config/secret readers for ``td_identify_server``."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import ak_files
import ti_config
import ti_proposal
import tis_scan
import ts_rules
from ts_errors import ConfigError

#: Default compilation album artist when rules.toml cannot be loaded.
_DEFAULT_COMPILATION_ARTIST = "Various Artists"


def build_entry(
    album_dir: Path,
    display_name: str,
    proposal: ti_proposal.IdentifyProposal | None,
    *,
    genre_policy: ti_config.GenrePolicy,
    write_musicbrainz_ids: bool = True,
    compilation_artist: str = _DEFAULT_COMPILATION_ARTIST,
    error: str | None = None,
) -> dict[str, object]:
    """Serialize one pending album queue entry including per-candidate track diffs."""
    if error is not None or proposal is None:
        return {
            "album": display_name,
            "album_path": str(album_dir),
            "selected_index": 0,
            "auto_pick_mbid": None,
            "degraded_reason": None,
            "error": error or "proposal missing",
            "candidates": [],
            "diffs": [],
            "candidate_diffs": [],
        }
    try:
        cand_diffs = [
            [
                diff.to_dict()
                for diff in ti_proposal.compute_track_diffs(
                    album_dir,
                    proposal.probes,
                    cand,
                    genre_policy=genre_policy,
                    write_musicbrainz_ids=write_musicbrainz_ids,
                    compilation_artist=compilation_artist,
                )
            ]
            for cand in proposal.candidates
        ]
    except (ak_files.OutsideRunFolderError, ConfigError) as err:
        return {
            "album": display_name,
            "album_path": str(album_dir),
            "selected_index": 0,
            "auto_pick_mbid": None,
            "degraded_reason": None,
            "error": str(err),
            "candidates": [],
            "diffs": [],
            "candidate_diffs": [],
        }
    return {
        "album": display_name,
        "album_path": str(album_dir),
        "selected_index": proposal.selected_index,
        "auto_pick_mbid": proposal.auto_pick_mbid,
        "degraded_reason": proposal.degraded_reason,
        "error": None,
        "candidates": [cand.to_dict() for cand in proposal.candidates],
        "diffs": [diff.to_dict() for diff in proposal.diffs],
        "candidate_diffs": cand_diffs,
    }


def load_initial_queue(
    album: Path | None,
    library: Path | None,
    genre_policy: ti_config.GenrePolicy,
    *,
    write_musicbrainz_ids: bool = True,
    compilation_artist: str = _DEFAULT_COMPILATION_ARTIST,
) -> list[dict[str, object]]:
    """Load the pending proposal queue for either one *album* or a whole *library*."""
    if album is not None:
        resolved = album.resolve()
        try:
            proposal = ti_proposal.load_proposal(resolved)
        except (ConfigError, OSError) as err:
            return [
                build_entry(
                    resolved,
                    resolved.name,
                    None,
                    genre_policy=genre_policy,
                    error=str(err),
                )
            ]
        if proposal is None:
            return []
        return [
            build_entry(
                resolved,
                resolved.name,
                proposal,
                genre_policy=genre_policy,
                write_musicbrainz_ids=write_musicbrainz_ids,
                compilation_artist=compilation_artist,
            )
        ]
    assert library is not None
    root = library.resolve()
    entries: list[dict[str, object]] = []
    for pending in tis_scan.pending_proposals(root):
        target = root / pending.album
        if pending.error is not None:
            entries.append(
                build_entry(
                    target,
                    pending.album,
                    None,
                    genre_policy=genre_policy,
                    error=pending.error,
                )
            )
            continue
        try:
            proposal = ti_proposal.load_proposal(target)
        except (ConfigError, OSError) as err:
            entries.append(
                build_entry(
                    target,
                    pending.album,
                    None,
                    genre_policy=genre_policy,
                    error=str(err),
                )
            )
            continue
        if proposal is not None:
            entries.append(
                build_entry(
                    target,
                    pending.album,
                    proposal,
                    genre_policy=genre_policy,
                    write_musicbrainz_ids=write_musicbrainz_ids,
                    compilation_artist=compilation_artist,
                )
            )
    return entries


def load_compilation_artist_soft(
    rules_path: Path | None, environ: Mapping[str, str]
) -> str:
    """Load ``[naming].compilation_artist``, defaulting to ``'Various Artists'``."""
    try:
        return ts_rules.load_rules(rules_path, environ).naming.compilation_artist
    except ConfigError:
        return _DEFAULT_COMPILATION_ARTIST


def load_settings_soft(
    rules_path: Path | None, environ: Mapping[str, str]
) -> ti_config.IdentifySettings:
    """Load ``[identify]`` settings, falling back to safe defaults on config errors."""
    try:
        return ti_config.load_identify_settings(rules_path, environ)
    except ConfigError:
        return ti_config.IdentifySettings()


def load_secret_soft(
    sources_path: Path | None, environ: Mapping[str, str]
) -> str | None:
    """Load ``acoustid_api_key`` purely so error strings can be scrubbed of it."""
    try:
        return ti_config.load_acoustid_key(sources_path, environ=environ)
    except ConfigError:
        return None
