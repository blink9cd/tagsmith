"""Real-loader validation, form-state codec, and atomic writes for ``rules.toml``.

Validates every rules document through both authoritative loaders: ``ts_rules.parse_rules``
for the tag half and ``ta_rules.parse_art_section`` for the ``[art]`` table. Renders
structured visual editor form state deterministically back into TOML, re-validating before
returning. Saves atomically via ``ak_files.replace_atomically`` (temp file, ``fsync``,
``os.replace``), refusing symlinks and never touching disk when validation fails.

Entry point assumptions: importable alone (bootstraps ``album/src``, ``art/src``, and
shared libraries via ``tagsmith_project`` if not already on ``sys.path``).
"""

from __future__ import annotations

import json
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final

_PROJECT_DIR = Path(__file__).resolve().parents[2]
_BOOTSTRAP_DIRS: Final = (
    str(_PROJECT_DIR / "tagsmith_project"),
    str(_PROJECT_DIR / "album" / "src"),
    str(_PROJECT_DIR / "art" / "src"),
    str(_PROJECT_DIR / "identify" / "src"),
)
for _entry in _BOOTSTRAP_DIRS:
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import tagsmith_project  # noqa: E402 - import follows the sys.path bootstrap above

tagsmith_project.add_shared_libraries(exit_on_failure=False)

import album_kit  # noqa: E402, F401 - puts album_kit/src on sys.path
import ak_files  # noqa: E402 - import follows bootstrap
import ak_run_folders  # noqa: E402 - import follows bootstrap
import ta_rules  # noqa: E402 - import follows bootstrap
import ti_config  # noqa: E402 - import follows bootstrap
import ts_rules  # noqa: E402 - import follows bootstrap
from ta_rules import ArtRules, FixCategory  # noqa: E402 - import follows bootstrap
from ts_char_types import CharKind  # noqa: E402 - import follows bootstrap
from ts_consistency_rules import ConsistencyCheck  # noqa: E402 - import follows bootstrap
from ts_errors import ConfigError  # noqa: E402 - import follows bootstrap
from ts_health_rules import (  # noqa: E402 - import follows bootstrap
    DEFAULT_FAKE_320_CUTOFF_HZ,
    DEFAULT_FAKE_320_MIN_KBPS,
    DEFAULT_GAIN_TARGET_DB,
)
from ts_naming_rules import NamingRules  # noqa: E402 - import follows bootstrap
from ts_rules import Rules  # noqa: E402 - import follows bootstrap

#: Ordered ``[characters]`` keys in emitted TOML.
_CHAR_KIND_KEYS: Final[tuple[tuple[str, CharKind], ...]] = (
    ("compatibility", CharKind.COMPATIBILITY),
    ("curly_quotes", CharKind.CURLY_QUOTES),
    ("dashes_ellipsis", CharKind.DASHES_ELLIPSIS),
    ("invisible", CharKind.INVISIBLE),
    ("accents", CharKind.ACCENTS),
)


@dataclass(frozen=True)
class LoadedRules:
    """Result of loading ``rules.toml`` for the visual editor."""

    path: Path
    raw_text: str | None
    state: dict[str, object]
    error: str | None = None


def validate_rules_text(text: str) -> tuple[Rules, ArtRules]:
    """Validate *text* through all real loaders (``ts_rules``, ``ta_rules``, ``ti_config``)."""
    rules = ts_rules.parse_rules(text)
    doc = tomllib.loads(text)
    art = ta_rules.parse_art_section(doc.get("art"))
    ti_config.parse_identify_settings(text)
    return rules, art


def rules_state_from_text(text: str | None) -> dict[str, object]:
    """Build the visual editor's structured JSON state from *text* (or safe defaults)."""
    if text is None:
        rules = ts_rules.default_rules()
        art = ArtRules()
        identify = ti_config.IdentifySettings()
    else:
        rules, art = validate_rules_text(text)
        identify = ti_config.parse_identify_settings(text)
    return {
        "schema": rules.schema,
        "fields": {
            "keep": list(rules.fields.keep),
            "remove": list(rules.fields.remove),
            "remove_if": [
                {"key": item.key, "pattern": item.pattern.pattern}
                for item in rules.fields.remove_if
            ],
        },
        "characters": {
            "preset": rules.characters.preset.value,
            **{
                key: rules.characters.actions[kind].value
                for key, kind in _CHAR_KIND_KEYS
            },
            "keep_values": sorted(rules.characters.keep_values),
        },
        "consistency": {
            "rename_tracks": rules.consistency.rename_tracks,
            **{
                check.value: rules.consistency.actions[check].value
                for check in ConsistencyCheck
            },
        },
        "capitalization": {
            "exceptions": sorted(rules.capitalization.exceptions),
        },
        "art": {
            "fix": sorted(item.value for item in art.fix),
            "min_px": art.min_px,
            "ask_ratio": art.ask_ratio,
            "max_px": art.max_px,
            "max_bytes": art.max_bytes,
            "sidecar_name": art.sidecar_name,
        },
        "health": {
            "gain_target_db": rules.health.gain_target_db,
            "fake_320_min_kbps": rules.health.fake_320_min_kbps,
            "fake_320_cutoff_hz": rules.health.fake_320_cutoff_hz,
        },
        "genres": {
            "canonical": list(rules.genres.canonical),
            "map": dict(rules.genres.mapping),
        },
        "naming": {
            "track_filename": rules.naming.track_filename,
            "album_folder": rules.naming.album_folder,
            "artist_folder": rules.naming.artist_folder,
            "disc_folder": rules.naming.disc_folder,
            "compilation_artist": rules.naming.compilation_artist,
            "fold_typable": rules.naming.fold_typable,
        },
        "identify": {
            "auto_apply": identify.auto_apply,
            "auto_pick_min_score": identify.auto_pick_min_score,
            "auto_pick_margin": identify.auto_pick_margin,
            "genre_policy": identify.genre_policy,
            "write_musicbrainz_ids": identify.write_musicbrainz_ids,
            "preferred_countries": list(identify.preferred_countries),
            "preferred_formats": list(identify.preferred_formats),
        },
    }


def _toml_str(value: object, label: str) -> str:
    r"""Format *value* as a TOML basic string (escaping U+007F DEL as ``\u007f``)."""
    if not isinstance(value, str):
        raise ConfigError(f"{label} must be a string")
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_str_list(value: object, label: str) -> str:
    """Format *value* as a TOML array of strings."""
    if not isinstance(value, list):
        raise ConfigError(f"{label} must be a list of strings")
    items = [_toml_str(item, label) for item in value]
    return "[" + ", ".join(items) + "]"


def _toml_bool(value: object, label: str) -> str:
    """Format *value* as a TOML boolean literal."""
    if not isinstance(value, bool):
        raise ConfigError(f"{label} must be true or false")
    return "true" if value else "false"


def _toml_int(value: object, label: str) -> str:
    """Format *value* as a TOML integer literal."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{label} must be an integer")
    return str(value)


def _toml_float(value: object, label: str) -> str:
    """Format *value* as a TOML float literal."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ConfigError(f"{label} must be a number")
    return repr(float(value))


def _section_mapping(state: Mapping[str, object], key: str) -> Mapping[str, object]:
    """Return *state[key]* as a mapping (or empty mapping when omitted)."""
    raw = state.get(key, {})
    if not isinstance(raw, Mapping):
        raise ConfigError(f"[{key}] must be a table")
    return raw


def _render_fields(fields: Mapping[str, object]) -> list[str]:
    """Render the ``[fields]`` table and ``[[fields.remove_if]]`` entries."""
    lines = [
        "[fields]",
        f"keep = {_toml_str_list(fields.get('keep', []), '[fields].keep')}",
        f"remove = {_toml_str_list(fields.get('remove', []), '[fields].remove')}",
    ]
    remove_if = fields.get("remove_if", [])
    if not isinstance(remove_if, list):
        raise ConfigError("[fields].remove_if must be a list of tables")
    for entry in remove_if:
        if not isinstance(entry, Mapping):
            raise ConfigError("each [[fields.remove_if]] entry must be a table")
        lines.extend(
            [
                "",
                "[[fields.remove_if]]",
                f"key = {_toml_str(entry.get('key', ''), '[[fields.remove_if]].key')}",
                f"pattern = {_toml_str(entry.get('pattern', ''), '[[fields.remove_if]].pattern')}",
            ]
        )
    return lines


def _render_characters(chars: Mapping[str, object]) -> list[str]:
    """Render the ``[characters]`` table."""
    lines = [
        "[characters]",
        f"preset = {_toml_str(chars.get('preset', 'keys_only'), '[characters].preset')}",
    ]
    for key, _kind in _CHAR_KIND_KEYS:
        if key in chars:
            lines.append(f"{key} = {_toml_str(chars[key], f'[characters].{key}')}")
    lines.append(
        f"keep_values = {_toml_str_list(chars.get('keep_values', []), '[characters].keep_values')}"
    )
    return lines


def _render_consistency(consistency: Mapping[str, object]) -> list[str]:
    """Render the ``[consistency]`` table."""
    lines = [
        "[consistency]",
        f"rename_tracks = {_toml_bool(consistency.get('rename_tracks', False), '[consistency].rename_tracks')}",
    ]
    for check in ConsistencyCheck:
        if check.value in consistency:
            lines.append(
                f"{check.value} = {_toml_str(consistency[check.value], f'[consistency].{check.value}')}"
            )
    return lines


def _render_capitalization(cap: Mapping[str, object]) -> list[str]:
    """Render the ``[capitalization]`` table."""
    return [
        "[capitalization]",
        f"exceptions = {_toml_str_list(cap.get('exceptions', []), '[capitalization].exceptions')}",
    ]


def _render_art(art: Mapping[str, object]) -> list[str]:
    """Render the ``[art]`` table."""
    default_fix = sorted(item.value for item in ta_rules.DEFAULT_FIX)
    return [
        "[art]",
        f"fix = {_toml_str_list(art.get('fix', default_fix), '[art].fix')}",
        f"min_px = {_toml_int(art.get('min_px', ArtRules.min_px), '[art].min_px')}",
        f"ask_ratio = {_toml_float(art.get('ask_ratio', ArtRules.ask_ratio), '[art].ask_ratio')}",
        f"max_px = {_toml_int(art.get('max_px', ArtRules.max_px), '[art].max_px')}",
        f"max_bytes = {_toml_int(art.get('max_bytes', ArtRules.max_bytes), '[art].max_bytes')}",
        f"sidecar_name = {_toml_str(art.get('sidecar_name', ArtRules.sidecar_name), '[art].sidecar_name')}",
    ]


def _render_health(health: Mapping[str, object]) -> list[str]:
    """Render the ``[health]`` table."""
    return [
        "[health]",
        f"gain_target_db = {_toml_float(health.get('gain_target_db', DEFAULT_GAIN_TARGET_DB), '[health].gain_target_db')}",
        f"fake_320_min_kbps = {_toml_int(health.get('fake_320_min_kbps', DEFAULT_FAKE_320_MIN_KBPS), '[health].fake_320_min_kbps')}",
        f"fake_320_cutoff_hz = {_toml_int(health.get('fake_320_cutoff_hz', DEFAULT_FAKE_320_CUTOFF_HZ), '[health].fake_320_cutoff_hz')}",
    ]


def _render_genres(genres: Mapping[str, object]) -> list[str]:
    """Render the ``[genres]`` table and optional ``[genres.map]`` sub-table."""
    lines = [
        "[genres]",
        f"canonical = {_toml_str_list(genres.get('canonical', []), '[genres].canonical')}",
    ]
    raw_map = genres.get("map", {})
    if not isinstance(raw_map, Mapping):
        raise ConfigError("[genres].map must be a table")
    if raw_map:
        lines.extend(["", "[genres.map]"])
        for src, dst in sorted(raw_map.items(), key=lambda pair: str(pair[0])):
            lines.append(
                f"{_toml_str(src, '[genres.map] key')} = {_toml_str(dst, '[genres.map] value')}"
            )
    return lines


def _render_naming(naming: Mapping[str, object]) -> list[str]:
    """Render the ``[naming]`` table, omitting it when every field equals its default."""
    defaults = NamingRules()
    track_val = naming.get("track_filename", defaults.track_filename)
    album_val = naming.get("album_folder", defaults.album_folder)
    artist_val = naming.get("artist_folder", defaults.artist_folder)
    disc_val = naming.get("disc_folder", defaults.disc_folder)
    comp_val = naming.get("compilation_artist", defaults.compilation_artist)
    fold_val = naming.get("fold_typable", defaults.fold_typable)
    lines = [
        "[naming]",
        f"track_filename = {_toml_str(track_val, '[naming].track_filename')}",
        f"album_folder = {_toml_str(album_val, '[naming].album_folder')}",
        f"artist_folder = {_toml_str(artist_val, '[naming].artist_folder')}",
        f"disc_folder = {_toml_str(disc_val, '[naming].disc_folder')}",
        f"compilation_artist = {_toml_str(comp_val, '[naming].compilation_artist')}",
        f"fold_typable = {_toml_bool(fold_val, '[naming].fold_typable')}",
    ]
    if (
        track_val == defaults.track_filename
        and album_val == defaults.album_folder
        and artist_val == defaults.artist_folder
        and disc_val == defaults.disc_folder
        and comp_val == defaults.compilation_artist
        and fold_val == defaults.fold_typable
    ):
        return []
    return lines


def _render_identify(identify: Mapping[str, object]) -> list[str]:
    """Render ``[identify]`` (never secrets), omitting the table when all values match defaults."""
    unknown = set(identify) - {
        "auto_apply",
        "auto_pick_min_score",
        "auto_pick_margin",
        "genre_policy",
        "write_musicbrainz_ids",
        "preferred_countries",
        "preferred_formats",
    }
    if unknown:
        raise ConfigError(f"unknown keys in [identify]: {sorted(unknown)}")
    defaults = ti_config.IdentifySettings()
    auto_apply = identify.get("auto_apply", defaults.auto_apply)
    min_score = identify.get("auto_pick_min_score", defaults.auto_pick_min_score)
    margin = identify.get("auto_pick_margin", defaults.auto_pick_margin)
    genre_policy = identify.get("genre_policy", defaults.genre_policy)
    write_mbids = identify.get("write_musicbrainz_ids", defaults.write_musicbrainz_ids)
    countries = identify.get("preferred_countries", list(defaults.preferred_countries))
    formats = identify.get("preferred_formats", list(defaults.preferred_formats))
    lines = [
        "[identify]",
        f"auto_apply = {_toml_bool(auto_apply, '[identify].auto_apply')}",
        f"auto_pick_min_score = {_toml_float(min_score, '[identify].auto_pick_min_score')}",
        f"auto_pick_margin = {_toml_float(margin, '[identify].auto_pick_margin')}",
        f"genre_policy = {_toml_str(genre_policy, '[identify].genre_policy')}",
        f"write_musicbrainz_ids = {_toml_bool(write_mbids, '[identify].write_musicbrainz_ids')}",
        f"preferred_countries = {_toml_str_list(countries, '[identify].preferred_countries')}",
        f"preferred_formats = {_toml_str_list(formats, '[identify].preferred_formats')}",
    ]
    if (
        auto_apply == defaults.auto_apply
        and not isinstance(min_score, bool)
        and isinstance(min_score, int | float)
        and float(min_score) == defaults.auto_pick_min_score
        and not isinstance(margin, bool)
        and isinstance(margin, int | float)
        and float(margin) == defaults.auto_pick_margin
        and genre_policy == defaults.genre_policy
        and write_mbids == defaults.write_musicbrainz_ids
        and countries == list(defaults.preferred_countries)
        and formats == list(defaults.preferred_formats)
    ):
        return []
    return lines


def render_rules_toml(state: Mapping[str, object]) -> str:
    """Render structured form *state* to valid ``rules.toml`` text and validate it."""
    blocks = [
        [f"schema = {ts_rules.SCHEMA_VERSION}"],
        _render_fields(_section_mapping(state, "fields")),
        _render_characters(_section_mapping(state, "characters")),
        _render_consistency(_section_mapping(state, "consistency")),
        _render_capitalization(_section_mapping(state, "capitalization")),
        _render_art(_section_mapping(state, "art")),
        _render_health(_section_mapping(state, "health")),
        _render_genres(_section_mapping(state, "genres")),
    ]
    naming_block = _render_naming(_section_mapping(state, "naming"))
    if naming_block:
        blocks.append(naming_block)
    identify_block = _render_identify(_section_mapping(state, "identify"))
    if identify_block:
        blocks.append(identify_block)
    text = "\n\n".join("\n".join(block) for block in blocks) + "\n"
    validate_rules_text(text)
    return text


def save_rules_text(target: Path, text: str) -> tuple[Rules, ArtRules]:
    """Validate *text* through both real loaders and write *target* atomically."""
    validated = validate_rules_text(text)
    if ak_run_folders.is_link_or_junction(target):
        raise ConfigError(f"refusing to write rules through symlink: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        ak_files.replace_atomically(target, text.encode("utf-8"))
    except OSError as error:  # pragma: no cover - OS failure mid-write
        raise ConfigError(f"could not save rules file {target}: {error}") from error
    return validated


def load_rules_for_editor(path: Path | None, environ: Mapping[str, str]) -> LoadedRules:
    """Resolve the rules path, refuse symlinks, and load valid or broken text for editing."""
    target = ts_rules.default_rules_path(environ) if path is None else path
    if ak_run_folders.is_link_or_junction(target):
        raise ConfigError(f"refusing to read or edit rules through symlink: {target}")
    if not target.exists():
        return LoadedRules(
            path=target,
            raw_text=None,
            state=rules_state_from_text(None),
            error=None,
        )
    raw_text = ts_rules.read_rules_text(target, environ)
    try:
        state = rules_state_from_text(raw_text)
    except ConfigError as err:
        return LoadedRules(
            path=target,
            raw_text=raw_text,
            state=rules_state_from_text(None),
            error=str(err),
        )
    return LoadedRules(path=target, raw_text=raw_text, state=state, error=None)


#: Exported list of valid ``[art].fix`` values for UI rendering.
ART_FIX_OPTIONS: Final[tuple[str, ...]] = tuple(item.value for item in FixCategory)
