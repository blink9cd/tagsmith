"""Atomic mode-``0o600`` ``acoustid_api_key`` persistence for ``sources.toml``.

Preserves comments, source switches, ``contact``, and ``[discogs].token`` while updating
or inserting the top-level ``acoustid_api_key`` key. Never writes secrets into
``rules.toml`` and never quotes a secret value in any error message.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Final

import ak_run_folders
import atomic_write
import ta_sources_config
from ts_errors import ConfigError

#: Required POSIX mode on ``sources.toml`` because it holds API credentials.
_SOURCES_MODE: Final = 0o600
#: Matches a top-level ``acoustid_api_key = ...`` assignment line (bare or quoted).
_KEY_LINE_RE: Final = re.compile(
    r"""^\s*(?:acoustid_api_key|"acoustid_api_key"|'acoustid_api_key')\s*="""
)
#: Matches the opening of any TOML table header.
_TABLE_RE: Final = re.compile(r"^\s*\[")


def _format_toml_str(value: str) -> str:
    r"""Format *value* as a TOML basic string (escaping U+007F DEL as ``\u007f``)."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _validate_api_key(api_key: object) -> str:
    """Validate *api_key* without ever quoting its value in raised errors."""
    if not isinstance(api_key, str):
        raise ConfigError("acoustid_api_key must be a non-empty string")
    if "\r" in api_key or "\n" in api_key or "\x00" in api_key:
        raise ConfigError("acoustid_api_key must not contain control characters")
    cleaned = api_key.strip()
    if not cleaned:
        raise ConfigError("acoustid_api_key must be a non-empty string")
    return cleaned


def _advance_multiline(line: str, quote: str | None) -> str | None:
    """Update active triple-quote multiline string delimiter across *line*.

    Ignores ``#`` comments outside strings, skips single-line quoted strings, and
    respects backslash escapes inside basic triple-double-quoted multiline strings.
    """
    idx = 0
    length = len(line)
    while idx < length:
        if quote is not None:
            if quote == '"""' and line[idx] == "\\":
                idx += 2
                continue
            if line.startswith(quote, idx):
                quote = None
                idx += 3
                continue
            idx += 1
            continue
        ch = line[idx]
        if ch == "#":
            break
        if line.startswith('"""', idx) or line.startswith("'''", idx):
            quote = line[idx : idx + 3]
            idx += 3
            continue
        if ch in ('"', "'"):
            idx += 1
            while idx < length and line[idx] != ch:
                idx += 2 if ch == '"' and line[idx] == "\\" else 1
            idx += 1
            continue
        idx += 1
    return quote


def _upsert_top_level_key(existing: str, formatted_line: str) -> str:
    """Replace top-level ``acoustid_api_key`` or insert it before the first table."""
    lines = existing.splitlines(keepends=True)
    first_table: int | None = None
    in_multiline: str | None = None
    for idx, line in enumerate(lines):
        if in_multiline is not None:
            in_multiline = _advance_multiline(line, in_multiline)
            continue
        if _TABLE_RE.match(line):
            first_table = idx
            break
        if _KEY_LINE_RE.match(line):
            lines[idx] = formatted_line + "\n"
            return "".join(lines)
        in_multiline = _advance_multiline(line, None)
    if first_table is None:
        sep = "" if not existing or existing.endswith("\n") else "\n"
        return f"{existing}{sep}{formatted_line}\n"
    insert_line = formatted_line + "\n"
    if first_table > 0 and lines[first_table - 1].strip():
        insert_line += "\n"
    return "".join([*lines[:first_table], insert_line, *lines[first_table:]])


def has_acoustid_api_key(sources_path: Path | None, environ: Mapping[str, str]) -> bool:
    """Return True if *sources_path* (or default ``sources.toml``) sets ``acoustid_api_key``."""
    target = (
        ta_sources_config.default_sources_path(environ)
        if sources_path is None
        else sources_path
    )
    if not target.exists():
        return False
    loaded = ta_sources_config.load_sources(target, environ)
    return loaded.acoustid_api_key is not None


def save_acoustid_api_key(sources_path: Path, api_key: object) -> None:
    """Atomically store *api_key* in *sources_path* (mode ``0o600``), preserving all else."""
    cleaned = _validate_api_key(api_key)
    if ak_run_folders.is_link_or_junction(sources_path):
        raise ConfigError(f"refusing to write sources through symlink: {sources_path}")
    existing = ""
    if sources_path.exists():
        try:
            loaded = atomic_write.read_bytes_nofollow(
                sources_path, max_bytes=ta_sources_config.MAX_SOURCES_BYTES
            )
            existing = loaded.data.decode("utf-8")
        except (atomic_write.ReadRefused, OSError, UnicodeDecodeError) as err:
            raise ConfigError(
                f"cannot read sources file {sources_path}: {type(err).__name__}"
            ) from None
        ta_sources_config.parse_sources(existing)
    updated = _upsert_top_level_key(
        existing, f"acoustid_api_key = {_format_toml_str(cleaned)}"
    )
    ta_sources_config.parse_sources(updated)
    sources_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        atomic_write.replace_bytes(
            sources_path, updated.encode("utf-8"), mode=_SOURCES_MODE
        )
    except OSError as err:  # pragma: no cover - OS failure mid-write
        raise ConfigError(
            f"could not save sources file {sources_path}: {type(err).__name__}"
        ) from None
