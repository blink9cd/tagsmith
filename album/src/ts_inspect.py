"""Track- and album-level ID3 inspection: field rules, character folding, consistency.

`inspect_track` reads an MP3's ID3v2 tag under `ts_inflate.install()` through
`ak_files.open_regular`, evaluates non-standard field rules and duplicate core
date/genre notices via `ts_fields.evaluate_fields`, and runs
`ts_chars.inspect_text_value` over every remaining non-lyrics, non-gain text frame
(MP3Gain's and ReplayGain's `TXXX` frames are skipped).
`inspect_album` adds the consistency pass (`ts_consistency`) over all of an
album's tracks and embeds each track's share in its `TrackPlan`. Pure plan output:
never mutates a track.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from mutagen import MutagenError
from mutagen.id3 import ID3, ID3NoHeaderError

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ts_inflate
from ak_files import open_regular
from ts_chars import TextCheck, inspect_text_value
from ts_consistency import (
    AlbumConsistencyPlan,
    TrackConsistencyPlan,
    plan_album_consistency,
)
from ts_errors import TagSliceError
from ts_fields import (
    GAIN_PREFIXES,
    FieldAction,
    FieldFinding,
    canonical_frame_key,
    evaluate_fields,
)
from ts_rules import Rules

#: Lyrics frame IDs that are never inspected for character folding.
_LYRICS_FRAMES: Final[frozenset[str]] = frozenset({"USLT", "SYLT"})
#: Case-insensitive prefixes of the hard-protected gain TXXX frames:
#: `TXXX:MP3GAIN_*` and `TXXX:REPLAYGAIN_*`, derived from `ts_fields.GAIN_PREFIXES`.
_TXXX_GAIN_PREFIXES: Final[tuple[str, ...]] = tuple(
    prefix for prefix in GAIN_PREFIXES if prefix.startswith("TXXX:")
)
#: Field actions that schedule a frame for removal during apply.
_REMOVE_ACTIONS: Final[frozenset[FieldAction]] = frozenset(
    {FieldAction.REMOVE, FieldAction.REMOVE_IF}
)


@dataclass(frozen=True)
class TrackPlan:
    """Inspection findings and planned mutations for one MP3 track.

    `consistency` is the track's consistency plan, set only by `inspect_album`.
    """

    path: Path
    field_findings: tuple[FieldFinding, ...]
    text_checks: tuple[TextCheck, ...]
    consistency: TrackConsistencyPlan | None = None

    @property
    def removed_keys(self) -> tuple[str, ...]:
        """Canonical keys of frames scheduled for removal."""
        return tuple(
            finding.key
            for finding in self.field_findings
            if not finding.duplicate and finding.action in _REMOVE_ACTIONS
        )

    @property
    def changed_checks(self) -> tuple[TextCheck, ...]:
        """Text frame checks whose character folding changes the value."""
        return tuple(check for check in self.text_checks if check.changed)

    @property
    def needs_change(self) -> bool:
        """Return True when a removal, a fold, or a consistency write is planned."""
        has_consistency_write = (
            self.consistency is not None and self.consistency.needs_write
        )
        return bool(self.removed_keys or self.changed_checks or has_consistency_write)


@dataclass(frozen=True)
class AlbumPlan:
    """Every track's plan (consistency share embedded) plus the album's consistency plan."""

    album: Path
    plans: tuple[TrackPlan, ...]
    consistency: AlbumConsistencyPlan

    @property
    def needs_change(self) -> bool:
        """Return True when any track has a planned change."""
        return any(plan.needs_change for plan in self.plans)


def is_inspectable_text_frame(key: str, frame: object) -> bool:
    """Return whether *frame* with canonical *key* is a non-lyrics editable text frame.

    Excludes `USLT`/`SYLT` lyrics frames, the gain frames `TXXX:MP3GAIN_*` and
    `TXXX:REPLAYGAIN_*` (any case), binary/URL frames, and timestamp frames (such as
    `TDRC` whose `.text` holds `ID3TimeStamp` objects).
    """
    base = key.split(":", 1)[0].upper()
    if base in _LYRICS_FRAMES:
        return False
    if key.upper().startswith(_TXXX_GAIN_PREFIXES):
        return False
    text = getattr(frame, "text", None)
    return isinstance(text, list) and all(isinstance(item, str) for item in text)


def _inspect_remaining_text(
    id3: ID3,
    removed: frozenset[str],
    rules: Rules,
) -> tuple[TextCheck, ...]:
    """Run character inspection on remaining non-lyrics text frames in *id3*."""
    checks: list[TextCheck] = []
    for frame_id, frame in sorted(
        id3.items(), key=lambda pair: canonical_frame_key(pair[0], pair[1])
    ):
        key = canonical_frame_key(frame_id, frame)
        if key in removed or not is_inspectable_text_frame(key, frame):
            continue
        for value in frame.text:
            check = inspect_text_value(key, value, rules.characters)
            if check.hits:
                checks.append(check)
    return tuple(checks)


def inspect_track(path: Path, rules: Rules) -> TrackPlan:
    """Inspect the MP3 at *path* under *rules* and return its immutable `TrackPlan`.

    Installs the mutagen inflate cap before reading. An MP3 with no ID3v2 header
    inspects cleanly with empty findings and no planned changes.
    """
    ts_inflate.install()
    try:
        with open_regular(path, "rb") as handle:
            id3 = ID3(handle, translate=False, load_v1=False)
    except ID3NoHeaderError:
        return TrackPlan(path=path, field_findings=(), text_checks=())
    except MutagenError as error:
        raise TagSliceError(f"{path.name}: unreadable ID3 tag: {error}") from error

    field_findings = evaluate_fields(id3, rules)
    removed = frozenset(
        finding.key
        for finding in field_findings
        if not finding.duplicate and finding.action in _REMOVE_ACTIONS
    )
    text_checks = _inspect_remaining_text(id3, removed, rules)
    return TrackPlan(
        path=path,
        field_findings=field_findings,
        text_checks=text_checks,
    )


def inspect_album(album: Path, tracks: Sequence[Path], rules: Rules) -> AlbumPlan:
    """Inspect every track of *album*, then plan the album's consistency pass.

    *tracks* should be all of the album's tracks: the album-wide checks judge the
    tracks they are given as the whole album. Each returned `TrackPlan` carries its
    `TrackConsistencyPlan` in `consistency`, so `needs_change` covers both entries.
    """
    return embed_consistency(
        album, [inspect_track(path, rules) for path in tracks], rules
    )


def embed_consistency(
    album: Path, plans: Sequence[TrackPlan], rules: Rules
) -> AlbumPlan:
    """Plan *album*'s consistency pass over track *plans* and embed each share.

    *plans* must cover all of the album's tracks, as for `inspect_album`. Raises
    `TagSliceError` on an unreadable tag or a malformed tail.
    """
    consistency = plan_album_consistency(album, plans, rules)
    embedded = tuple(
        dataclasses.replace(plan, consistency=track)
        for plan, track in zip(plans, consistency.tracks, strict=True)
    )
    return AlbumPlan(album=album, plans=embedded, consistency=consistency)
