"""`sources.toml`: sources, Discogs token, AcoustID API key, and optional contact.

It sits beside `rules.toml` and must be readable by its owner only (POSIX), since it
holds the user's own API credentials; secrets are held in `Secret` and never printed.

    contact = "<contact>"          # optional; added to the User-Agent
    acoustid_api_key = "<key>"     # optional; AcoustID client key for identify
    [apple]
    enabled = true
    [cover_art_archive]
    enabled = true
    [discogs]
    enabled = true
    token = "<discogs-token>"      # Discogs is asked only with a token
    [deezer]
    enabled = true
"""

from __future__ import annotations

import os
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_files
import ts_rules
from ta_types import SOURCE_ORDER, Secret, SourceName
from ts_errors import ConfigError

#: The file's name beside `rules.toml`.
SOURCES_FILE: Final = "sources.toml"
#: A bound on the file's size: it holds a few short lines.
MAX_SOURCES_BYTES: Final = 64 * 1024
#: Permission bits that let anyone but the owner read or write the file.
_NOT_OWNER_BITS: Final = stat.S_IRWXG | stat.S_IRWXO
_TOP_KEYS: Final = frozenset({"contact", "acoustid_api_key", *SOURCE_ORDER})


@dataclass(frozen=True)
class SourcesConfig:
    """Validated `sources.toml`."""

    enabled: Mapping[SourceName, bool] = field(
        default_factory=lambda: MappingProxyType({s: True for s in SOURCE_ORDER})
    )
    discogs_token: Secret | None = None
    contact: str | None = None
    acoustid_api_key: Secret | None = None

    def is_on(self, source: SourceName) -> bool:
        """True when *source* is enabled (Discogs also needs a token)."""
        if source is SourceName.DISCOGS and self.discogs_token is None:
            return False
        return self.enabled.get(source, True)


def default_sources_path(environ: Mapping[str, str]) -> Path:
    """Return `sources.toml` beside the default `rules.toml`."""
    return ts_rules.default_rules_path(environ).with_name(SOURCES_FILE)


def chosen_sources_path(sources: Path | None, rules: Path | None) -> Path | None:
    """*sources*, else `sources.toml` beside an explicit *rules* file when there is one.

    None means the default `sources.toml`. Shared by `art` and `art-sweep` so both
    resolve the file the same way.
    """
    if sources is not None:
        return Path(sources)
    if rules is not None:
        beside = Path(rules).with_name(SOURCES_FILE)
        return beside if os.path.lexists(beside) else None
    return None


def _table(doc: Mapping[str, object], source: SourceName) -> Mapping[str, object]:
    """Return *source*'s table, validating its keys."""
    raw = doc.get(source, {})
    if not isinstance(raw, dict):
        raise ConfigError(f"[{source}] must be a table")
    allowed = {"enabled", "token"} if source is SourceName.DISCOGS else {"enabled"}
    unknown = set(raw) - allowed
    if unknown:
        raise ConfigError(f"unknown keys in [{source}]: {sorted(unknown)}")
    if not isinstance(raw.get("enabled", True), bool):
        raise ConfigError(f"[{source}].enabled must be true or false")
    return raw


def _secret(table: Mapping[str, object], key: str, label: str) -> Secret | None:
    """Return *key* as a `Secret`, refusing empty or non-string values unquoted."""
    if key not in table:
        return None
    value = table[key]
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{label} must be a non-empty string")
    return Secret(value.strip())


def parse_sources(text: str) -> SourcesConfig:
    """Validate `sources.toml` *text*; no message ever quotes a secret."""
    try:
        doc = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        raise ConfigError("sources.toml is not valid TOML") from None
    unknown = set(doc) - _TOP_KEYS
    if unknown:
        raise ConfigError(f"unknown keys in sources.toml: {sorted(unknown)}")
    contact = doc.get("contact")
    if contact is not None and (not isinstance(contact, str) or not contact.strip()):
        raise ConfigError("sources.toml contact must be a non-empty string")
    tables = {source: _table(doc, source) for source in SOURCE_ORDER}
    return SourcesConfig(
        enabled=MappingProxyType(
            {
                source: bool(tables[source].get("enabled", True))
                for source in SOURCE_ORDER
            }
        ),
        discogs_token=_secret(tables[SourceName.DISCOGS], "token", "[discogs].token"),
        contact=contact.strip() if isinstance(contact, str) else None,
        acoustid_api_key=_secret(
            doc, "acoustid_api_key", "sources.toml acoustid_api_key"
        ),
    )


def _read_owned(target: Path) -> bytes:
    """Open *target* once without following symlinks and check its opened mode."""
    try:
        data, mode = ak_files.read_regular_with_mode(
            target, MAX_SOURCES_BYTES + 1, follow=False
        )
    except ak_files.NotRegularFileError:
        raise ConfigError(f"{target} is not a regular file") from None
    if (  # pragma: only-on posix - no POSIX mode bits on Windows
        os.name == "posix" and mode & _NOT_OWNER_BITS
    ):
        raise ConfigError(
            f"{target} must be readable by its owner only (chmod 600): it holds a token"
        )
    return data


def load_sources(path: Path | None, environ: Mapping[str, str]) -> SourcesConfig:
    """Load `sources.toml` from *path* or beside the default rules; refuse a shared file."""
    target = default_sources_path(environ) if path is None else path
    try:
        data = _read_owned(target)
        text = data.decode("utf-8")
    except FileNotFoundError:
        if path is None:
            return SourcesConfig()
        raise ConfigError(f"sources file not found: {target}") from None
    except (OSError, UnicodeDecodeError) as err:
        raise ConfigError(
            f"cannot read sources file {target}: {type(err).__name__}"
        ) from err
    if len(data) > MAX_SOURCES_BYTES:
        raise ConfigError(f"{target} exceeds {MAX_SOURCES_BYTES} bytes")
    return parse_sources(text)
