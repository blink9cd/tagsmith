"""`[identify]` rules parsing and mode-0600 AcoustID API key loading.

Reads `[identify]` from `rules.toml` (falling back to safe defaults when absent) and
loads `acoustid_api_key` from TagSmith's `sources.toml` with a fallback to AlbumSmith's
`$XDG_CONFIG_HOME/albumsmith/secrets.toml` (or `~/.config/albumsmith/secrets.toml`).
Both secret files are checked for owner-only permissions (`0o600`) on POSIX through
`os.fstat` on the opened descriptor, and no error message ever quotes a secret value.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import ti_located  # noqa: F401 - puts album/src and shared libraries on sys.path
import ak_files
import ik_models
import ts_rules
from ts_errors import ConfigError

#: Valid genre policy names for `[identify].genre_policy`.
GenrePolicy = Literal["keep_existing", "musicbrainz"]
#: TagSmith sources filename beside `rules.toml`.
SOURCES_FILE: Final = "sources.toml"
#: Generic client name sent in the User-Agent header; contact is appended only when set.
CLIENT_NAME: Final = "tagsmith"
#: Relative path under the XDG config directory for AlbumSmith's secrets fallback.
ALBUMSMITH_SECRETS_RELATIVE: Final = Path("albumsmith") / "secrets.toml"
#: Size cap for `sources.toml` and `secrets.toml` reads.
MAX_SOURCES_BYTES: Final = 64 * 1024
#: Group/other permission bits rejected on POSIX secret files.
_NOT_OWNER_BITS: Final = stat.S_IRWXG | stat.S_IRWXO
#: Allowed keys inside `[identify]`.
_IDENTIFY_KEYS: Final[frozenset[str]] = frozenset(
    {
        "auto_pick_min_score",
        "auto_pick_margin",
        "preferred_countries",
        "preferred_formats",
        "genre_policy",
        "write_musicbrainz_ids",
        "auto_apply",
    }
)
#: Allowed values for `[identify].genre_policy`.
_GENRE_POLICIES: Final[frozenset[str]] = frozenset({"keep_existing", "musicbrainz"})


@dataclass(frozen=True)
class IdentifySettings:
    """Validated `[identify]` configuration from `rules.toml`."""

    auto_pick_min_score: float = 0.85
    auto_pick_margin: float = 0.10
    preferred_countries: tuple[str, ...] = ()
    preferred_formats: tuple[str, ...] = ()
    genre_policy: GenrePolicy = "keep_existing"
    write_musicbrainz_ids: bool = True
    auto_apply: bool = False

    def to_identify_config(self) -> ik_models.IdentifyConfig:
        """Convert threshold and preference fields into `ik_models.IdentifyConfig`."""
        return ik_models.IdentifyConfig(
            auto_pick_min_score=self.auto_pick_min_score,
            auto_pick_margin=self.auto_pick_margin,
            preferred_countries=self.preferred_countries,
            preferred_formats=self.preferred_formats,
        )

    def digest(self) -> str:
        """Return a deterministic SHA-256 hex digest of these settings."""
        payload = {
            "auto_pick_min_score": self.auto_pick_min_score,
            "auto_pick_margin": self.auto_pick_margin,
            "preferred_countries": list(self.preferred_countries),
            "preferred_formats": list(self.preferred_formats),
            "genre_policy": self.genre_policy,
            "write_musicbrainz_ids": self.write_musicbrainz_ids,
            "auto_apply": self.auto_apply,
        }
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()


def _parse_unit_float(table: Mapping[str, object], key: str, default: float) -> float:
    """Parse an optional float in `[0.0, 1.0]` from *table*, rejecting booleans."""
    if key not in table:
        return default
    raw = table[key]
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise ConfigError(f"[identify].{key} must be a number between 0.0 and 1.0")
    value = float(raw)
    if not math.isfinite(value) or not (0.0 <= value <= 1.0):
        raise ConfigError(f"[identify].{key} must be between 0.0 and 1.0")
    return value


def _parse_str_list(table: Mapping[str, object], key: str) -> tuple[str, ...]:
    """Parse an optional list of non-empty strings from *table*."""
    if key not in table:
        return ()
    raw = table[key]
    if not isinstance(raw, list) or not all(
        isinstance(item, str) and item.strip() for item in raw
    ):
        raise ConfigError(f"[identify].{key} must be a list of non-empty strings")
    return tuple(item.strip() for item in raw)


def _parse_bool(table: Mapping[str, object], key: str, default: bool) -> bool:
    """Parse an optional boolean from *table*."""
    if key not in table:
        return default
    raw = table[key]
    if not isinstance(raw, bool):
        raise ConfigError(f"[identify].{key} must be true or false")
    return raw


def _parse_genre_policy(table: Mapping[str, object]) -> GenrePolicy:
    """Parse `[identify].genre_policy`."""
    raw = table.get("genre_policy", "keep_existing")
    if not isinstance(raw, str) or raw not in _GENRE_POLICIES:
        raise ConfigError(
            "[identify].genre_policy must be 'keep_existing' or 'musicbrainz'"
        )
    return "musicbrainz" if raw == "musicbrainz" else "keep_existing"


def parse_identify_settings(text: str) -> IdentifySettings:
    """Parse `[identify]` from `rules.toml` *text*."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"invalid rules TOML: {err}") from err
    raw = doc.get("identify")
    if raw is None:
        return IdentifySettings()
    if not isinstance(raw, dict):
        raise ConfigError("[identify] must be a table")
    unknown = set(raw) - _IDENTIFY_KEYS
    if unknown:
        raise ConfigError(f"unknown keys in [identify]: {sorted(unknown)}")
    return IdentifySettings(
        auto_pick_min_score=_parse_unit_float(raw, "auto_pick_min_score", 0.85),
        auto_pick_margin=_parse_unit_float(raw, "auto_pick_margin", 0.10),
        preferred_countries=_parse_str_list(raw, "preferred_countries"),
        preferred_formats=_parse_str_list(raw, "preferred_formats"),
        genre_policy=_parse_genre_policy(raw),
        write_musicbrainz_ids=_parse_bool(raw, "write_musicbrainz_ids", True),
        auto_apply=_parse_bool(raw, "auto_apply", False),
    )


def load_identify_settings(
    rules_path: Path | None,
    environ: Mapping[str, str] | None = None,
) -> IdentifySettings:
    """Load `IdentifySettings` from *rules_path* or the default XDG `rules.toml`."""
    env = os.environ if environ is None else environ
    text = ts_rules.read_rules_text(rules_path, env)
    if text is None:
        return IdentifySettings()
    return parse_identify_settings(text)


def default_sources_path(environ: Mapping[str, str]) -> Path:
    """Return `sources.toml` beside the default `rules.toml`."""
    return ts_rules.default_rules_path(environ).with_name(SOURCES_FILE)


def chosen_sources_path(sources: Path | None, rules: Path | None) -> Path | None:
    """Return *sources*, else `sources.toml` beside explicit *rules* if it exists."""
    if sources is not None:
        return Path(sources)
    if rules is not None:
        beside = Path(rules).with_name(SOURCES_FILE)
        return beside if os.path.lexists(beside) else None
    return None


def default_albumsmith_secrets_path(environ: Mapping[str, str]) -> Path:
    """Return `$XDG_CONFIG_HOME/albumsmith/secrets.toml` or `~/.config/albumsmith/secrets.toml`."""
    config = environ.get(ts_rules.CONFIG_ENV, "")
    if config and Path(config).is_absolute():
        return Path(config) / ALBUMSMITH_SECRETS_RELATIVE
    home = environ.get(ts_rules.HOME_ENV)
    base = Path(home) if home else Path.home()
    return base / ts_rules.HOME_CONFIG_DIR / ALBUMSMITH_SECRETS_RELATIVE


def _is_posix() -> bool:
    """Return True on POSIX hosts (isolated so tests can exercise mode checks safely)."""
    return os.name == "posix"


def _read_owned(target: Path) -> bytes:
    """Open *target* once without following symlinks and check owner-only POSIX mode."""
    data, mode = ak_files.read_regular_with_mode(
        target, MAX_SOURCES_BYTES + 1, follow=False
    )
    if (  # pragma: only-on posix - POSIX mode bits unavailable on Windows
        _is_posix() and (mode & _NOT_OWNER_BITS)
    ):
        raise ConfigError(
            f"{target} must be readable by its owner only (chmod 600): it holds an API key"
        )
    return data


def _extract_acoustid_key(target: Path, *, required: bool) -> str | None:
    """Read and validate `acoustid_api_key` from *target* without leaking secrets."""
    try:
        data = _read_owned(target)
        text = data.decode("utf-8")
    except FileNotFoundError:
        if required:
            raise ConfigError(f"sources file not found: {target}") from None
        return None
    except (OSError, UnicodeDecodeError) as err:
        raise ConfigError(
            f"cannot read secret file {target}: {type(err).__name__}"
        ) from None
    if len(data) > MAX_SOURCES_BYTES:
        raise ConfigError(f"{target} exceeds {MAX_SOURCES_BYTES} bytes")
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise ConfigError(f"{target.name} is not valid TOML") from None
    if "acoustid_api_key" not in doc:
        return None
    raw = doc["acoustid_api_key"]
    if not isinstance(raw, str) or not raw.strip():
        raise ConfigError(f"{target.name} acoustid_api_key must be a non-empty string")
    return raw.strip()


def user_agent(version: str, contact: str | None = None) -> str:
    """Return the User-Agent: client name and version, plus contact when set."""
    base = f"{CLIENT_NAME}/{version}"
    return f"{base} ( {contact} )" if contact else base


def load_contact(
    sources_path: Path | None,
    *,
    environ: Mapping[str, str] | None = None,
) -> str | None:
    """Load optional `contact` string from TagSmith's `sources.toml`, or return `None`."""
    env = os.environ if environ is None else environ
    target = default_sources_path(env) if sources_path is None else Path(sources_path)
    try:
        data = ak_files.read_regular(target, MAX_SOURCES_BYTES + 1, follow=False)
        text = data.decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as err:
        raise ConfigError(
            f"cannot read sources file {target}: {type(err).__name__}"
        ) from None
    if len(data) > MAX_SOURCES_BYTES:
        raise ConfigError(f"{target} exceeds {MAX_SOURCES_BYTES} bytes")
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise ConfigError(f"{target.name} is not valid TOML") from None
    contact = doc.get("contact")
    if contact is None:
        return None
    if not isinstance(contact, str) or not contact.strip():
        raise ConfigError(f"{target.name} contact must be a non-empty string")
    return contact.strip()


def load_acoustid_key(
    sources_path: Path | None,
    *,
    environ: Mapping[str, str] | None = None,
    albumsmith_secrets_path: Path | None = None,
) -> str | None:
    """Load `acoustid_api_key` from TagSmith `sources.toml`, falling back to AlbumSmith.

    Checks mode `0o600` on POSIX before trusting either file. Returns `None` when
    neither file defines `acoustid_api_key`.
    """
    env = os.environ if environ is None else environ
    target = default_sources_path(env) if sources_path is None else Path(sources_path)
    key = _extract_acoustid_key(target, required=sources_path is not None)
    if key is not None:
        return key
    fallback = (
        default_albumsmith_secrets_path(env)
        if albumsmith_secrets_path is None
        else Path(albumsmith_secrets_path)
    )
    return _extract_acoustid_key(fallback, required=False)
