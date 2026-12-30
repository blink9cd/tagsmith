"""Album-wide cross-track consistency checks for tagsmith.

Evaluates seven checks over one album's tag snapshots: `artist_album_artist`,
`track_numbers`, `disc_numbers`, `numbering`, `one_album_one_value`, `compilation` and
`filenames` (with read-only album and artist folder-name notices). Each finding carries
the check's configured action; a check whose action is `ignore` yields nothing.

Conventions the caller relies on:

- `after is None` means report-only, and such a finding's action is always `report`:
  `numbering`, `one_album_one_value`, every folder notice, a multi-disc track with no
  usable `TPOS`, and any finding with no deterministic target (never guess).
- `after == ""` on a `TCMP` finding means remove the frame.
- A `filenames` finding with `after` set is a planned rename only when its action is
  `fix`, which happens only under `filenames = "fix"` plus `rename_tracks = true`;
  folders are never moved. Collisions between planned names are the caller's.

The filename and folder-name logic lives in `ts_album_names`; this module re-exports
its two public helpers. Pure: no I/O. The entry point assumes snapshots already carry
any per-track text fixes the caller wants reflected in expected filenames.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, NamedTuple

from ts_album_names import (
    NameFinding,
    check_folder_names,
    check_track_filename,
    expected_track_filename,
    sanitize_filename_part,
    track_width,
)
from ts_char_types import CharRules
from ts_consistency_rules import CheckAction, ConsistencyCheck, ConsistencyRules
from ts_naming_rules import NamingRules

#: The brief's public names; the two filename helpers live in `ts_album_names`.
__all__ = [
    "AlbumFinding",
    "TrackTagSnapshot",
    "check_album_consistency",
    "expected_track_filename",
    "sanitize_filename_part",
]

#: Album-artist value marking a compilation, compared case-insensitively.
VARIOUS_ARTISTS: Final = "various artists"
#: `TCMP` value marking a compilation.
COMPILATION_FLAG: Final = "1"
#: Most missing track numbers a gap notice lists before it gives only a count.
MAX_LISTED_GAPS: Final = 20
#: Shown in a disagreement notice for a track whose value is empty.
EMPTY_LABEL: Final = "(empty)"

#: `TRCK` / `TPOS`: a positive number with an optional `/total`, both bounded in length.
_NUMBER_PAIR: Final = re.compile(r"\s*([0-9]{1,6})\s*(?:/\s*([0-9]{0,6})\s*)?")
#: Most digits a track or disc number may have; longer runs are not numbers here.
MAX_NUMBER_DIGITS: Final = 6
#: Leading digit run of a filename, compared with `TRCK` only when short enough.
_LEADING_NUMBER: Final = re.compile(r"[0-9]+")
#: Four-digit year at the start of `TDRC`.
_YEAR: Final = re.compile(r"\s*([0-9]{4})")


@dataclass(frozen=True)
class TrackTagSnapshot:
    """One track's tag values and location, as the album checks read them."""

    rel_path: str
    filename: str
    title: str
    artist: str
    album_artist: str
    album: str
    track_raw: str
    disc_raw: str
    year: str
    genre: str
    compilation: str
    sort_album: str | None = None
    sort_artist: str | None = None
    sort_album_artist: str | None = None
    sort_title: str | None = None


@dataclass(frozen=True)
class AlbumFinding:
    """One album-check result; `after is None` marks it report-only."""

    check: ConsistencyCheck
    rel_path: str | None
    frame_key: str | None
    before: str
    after: str | None
    action: CheckAction
    message: str
    #: True when `message` already names `before`, so a notice line must not repeat it.
    message_names_before: bool = False


@dataclass(frozen=True)
class _Parsed:
    """A snapshot with its parsed track number and disc (None when unusable)."""

    track: TrackTagSnapshot
    num: int | None
    disc: int | None


@dataclass(frozen=True)
class _Context:
    """Everything the checks share: parsed tracks grouped by disc, and the rules.

    `discs` holds placed tracks only; `unplaced` are a multi-disc album's tracks with
    no usable `TPOS`, kept out of every per-disc total, gap and duplicate.
    """

    parsed: tuple[_Parsed, ...]
    discs: dict[int, tuple[_Parsed, ...]]
    unplaced: tuple[_Parsed, ...]
    multi_disc: bool
    consistency: ConsistencyRules
    char_rules: CharRules
    naming: NamingRules = NamingRules()

    def action(self, check: ConsistencyCheck) -> CheckAction:
        """Return the configured action for *check*."""
        return self.consistency.actions[check]

    def tracks(self) -> list[TrackTagSnapshot]:
        """Return the snapshots in input order."""
        return [p.track for p in self.parsed]

    def disc_total(self, disc: int) -> int:
        """Return a disc's track total: its track count, or its highest number."""
        group = self.discs[disc]
        return max([len(group), *(p.num for p in group if p.num is not None)])


def _parse_total(raw: str) -> int | None:
    """Return the positive `/total` of a well-formed `N/T` value, else None."""
    match = _NUMBER_PAIR.fullmatch(raw)
    total = None if match is None else match.group(2)
    return int(total) if total and int(total) > 0 else None


def _parse_number(raw: str) -> int | None:
    """Return the positive leading number of a `N` or `N/T` value, else None."""
    match = _NUMBER_PAIR.fullmatch(raw)
    if match is None:
        return None
    value = int(match.group(1))
    return value if value > 0 else None


class _Hit(NamedTuple):
    """One tag-check result before the dispatcher stamps its check and action."""

    track: TrackTagSnapshot | None
    frame_key: str
    before: str
    after: str | None
    message: str


def _album_artist(tracks: Sequence[TrackTagSnapshot]) -> str | None:
    """Return the non-empty `TPE2` every track shares, else None."""
    values = {t.album_artist for t in tracks}
    return values.pop() or None if len(values) == 1 else None


def _is_various(
    tracks: Sequence[TrackTagSnapshot],
    compilation_artist: str = VARIOUS_ARTISTS,
) -> bool:
    """Return True when any track's `TPE2` matches *compilation_artist*."""
    target = compilation_artist.strip().casefold()
    return any(t.album_artist.strip().casefold() == target for t in tracks)


def _check_artist_album_artist(ctx: _Context) -> list[_Hit]:
    """Align each `TPE1` to a unanimous `TPE2` on a non-compilation album."""
    tracks = ctx.tracks()
    album_artist = _album_artist(tracks)
    flagged = any(t.compilation.strip() == COMPILATION_FLAG for t in tracks)
    if (
        album_artist is None
        or flagged
        or _is_various(tracks, ctx.naming.compilation_artist)
    ):
        return []
    message = "track artist differs from the album artist"
    return [
        _Hit(t, "TPE1", t.artist, album_artist, message)
        for t in tracks
        if t.artist != album_artist
    ]


def _check_track_numbers(ctx: _Context) -> list[_Hit]:
    """Rewrite each parseable `TRCK` as zero-padded `NN/TT` for its disc."""
    found = []
    for disc, group in ctx.discs.items():
        total = ctx.disc_total(disc)
        width = track_width(total)
        for p in group:
            target = None if p.num is None else f"{p.num:0{width}d}/{total:0{width}d}"
            if target is not None and p.track.track_raw != target:
                message = f"track number should read {target}"
                found.append(_Hit(p.track, "TRCK", p.track.track_raw, target, message))
    return found


def _check_disc_numbers(ctx: _Context) -> list[_Hit]:
    """Write `TPOS` as `D/N` when tracks sit on two or more discs.

    An album whose placed tracks share one disc is left as set, even when
    that disc is not 1. A multi-disc track with no usable `TPOS` is reported, never
    assigned a disc.
    """
    found = []
    if len(ctx.discs) > 1:
        disc_count = max(ctx.discs)
        targets = [
            (p.track, f"{disc}/{disc_count}")
            for disc, group in ctx.discs.items()
            for p in group
        ]
        found = [
            _Hit(t, "TPOS", t.disc_raw, target, f"disc number should read {target}")
            for t, target in targets
            if t.disc_raw != target
        ]
    message = "multi-disc album: disc number missing or unusable"
    found.extend(
        _Hit(p.track, "TPOS", p.track.disc_raw, None, message) for p in ctx.unplaced
    )
    return found


def _gap_message(disc: int, group: Sequence[_Parsed]) -> str | None:
    """Describe the missing numbers in 1..max on *disc*, or None when there are none."""
    present = {p.num for p in group if p.num is not None}
    highest = max(present, default=0)
    missing_count = highest - len(present)
    if missing_count == 0:
        return None
    if missing_count > MAX_LISTED_GAPS:
        return f"disc {disc}: {missing_count} track numbers missing below {highest}"
    missing = [str(n) for n in range(1, highest) if n not in present]
    return f"disc {disc}: missing track numbers {', '.join(missing)}"


def _track_numbering_issues(
    p: _Parsed, counts: Counter[int | None], *, check_leading_number: bool = True
) -> list[str]:
    """Return why one track's numbering is wrong: unparseable, duplicate or misnamed."""
    if p.num is None:
        return [f"track number {p.track.track_raw!r} is not a positive number"]
    issues = []
    if counts[p.num] > 1:
        issues.append(f"duplicate track number {p.num} on disc {p.disc}")
    if check_leading_number:
        lead = _LEADING_NUMBER.match(p.track.filename)
        short = lead is not None and len(lead.group()) <= MAX_NUMBER_DIGITS
        if lead is not None and short and int(lead.group()) != p.num:
            issues.append(
                f"filename number {lead.group()} disagrees with track {p.num}"
            )
    return issues


def _check_numbering(ctx: _Context) -> list[_Hit]:
    """Report gaps, duplicates, unparseable `TRCK` and filename-number mismatches."""
    found = []
    starts_with_track = ctx.naming.track_filename.lstrip().startswith("{track")
    for disc, group in ctx.discs.items():
        gap = _gap_message(disc, group)
        if gap is not None:
            found.append(_Hit(None, "TRCK", "", None, gap))
        counts = Counter(p.num for p in group)
        for p in group:
            found.extend(
                _Hit(p.track, "TRCK", p.track.track_raw, None, issue)
                for issue in _track_numbering_issues(
                    p, counts, check_leading_number=starts_with_track
                )
            )
    return found


def _year_of(raw: str) -> str:
    """Return the four-digit year leading a `TDRC` value, else the stripped value."""
    match = _YEAR.match(raw)
    return raw.strip() if match is None else match.group(1)


#: Album-level frames every track must agree on, with how each is read for comparison.
_ALBUM_FIELDS: Final[tuple[tuple[str, Callable[[TrackTagSnapshot], str]], ...]] = (
    ("TALB", lambda t: t.album),
    ("TPE2", lambda t: t.album_artist),
    ("TDRC", lambda t: _year_of(t.year)),
    ("TCON", lambda t: t.genre),
)


def _check_one_album_one_value(ctx: _Context) -> list[_Hit]:
    """Report each album-level frame on which the tracks disagree (never guessed)."""
    found = []
    for frame_key, read in _ALBUM_FIELDS:
        values = sorted({read(t) for t in ctx.tracks()})
        if len(values) > 1:
            shown = " | ".join(v or EMPTY_LABEL for v in values)
            message = f"tracks disagree on {frame_key}"
            found.append(_Hit(None, frame_key, shown, None, message))
    return found


def _compilation_target(
    tracks: Sequence[TrackTagSnapshot],
    compilation_artist: str = VARIOUS_ARTISTS,
) -> str | None:
    """Return the deterministic `TCMP` target, or None when undecided.

    The target is "1" for a compilation and "" (remove the frame) otherwise.
    """
    if _is_various(tracks, compilation_artist):
        return COMPILATION_FLAG
    artists = {t.artist for t in tracks}
    album_artist = _album_artist(tracks)
    if album_artist is not None and artists == {album_artist}:
        return ""
    flags = {t.compilation.strip() for t in tracks}
    no_album_artist = all(not t.album_artist for t in tracks)
    if no_album_artist and len(artists) > 1 and (len(flags) > 1 or "" in flags):
        return COMPILATION_FLAG
    return None


def _check_compilation(ctx: _Context) -> list[_Hit]:
    """Set `TCMP` on a compilation, clear it on a single-artist album."""
    tracks = ctx.tracks()
    target = _compilation_target(tracks, ctx.naming.compilation_artist)
    if target is None:
        return []
    message = "mark as a compilation" if target else "clear the compilation flag"
    return [
        _Hit(t, "TCMP", t.compilation, target, message)
        for t in tracks
        # Raw comparison, so a padded " 1 " is rewritten to the normalized "1".
        if t.compilation != target
    ]


def _rename_action(ctx: _Context) -> CheckAction:
    """Return `fix` only for `filenames = "fix"` plus `rename_tracks`, else `report`."""
    fix = ctx.action(ConsistencyCheck.FILENAMES) is CheckAction.FIX
    return (
        CheckAction.FIX if fix and ctx.consistency.rename_tracks else CheckAction.REPORT
    )


def _shared_value(values: set[str]) -> str:
    """Return the sole value in *values* when unanimous, else empty string."""
    return next(iter(values)) if len(values) == 1 else ""


def _check_filenames(
    ctx: _Context, album_dir_name: str, artist_dir_name: str | None
) -> list[NameFinding]:
    """Check each numbered track's filename against `[naming]`, then folder notices."""
    found = []
    rename = _rename_action(ctx)
    disc_total = max(ctx.discs, default=1)
    for disc, group in ctx.discs.items():
        width = track_width(ctx.disc_total(disc))
        for p in group:
            if p.num is not None:
                found.extend(
                    check_track_filename(
                        p.track,
                        p.num,
                        width,
                        rename,
                        ctx.char_rules,
                        naming=ctx.naming,
                        album_artist=p.track.album_artist,
                        album=p.track.album,
                        disc=disc,
                        disc_total=disc_total,
                        year=_year_of(p.track.year),
                    )
                )
    tracks = ctx.tracks()
    albums = {t.album for t in tracks}
    found.extend(
        check_folder_names(
            album_dir_name,
            artist_dir_name,
            albums,
            ctx.char_rules,
            naming=ctx.naming,
            artist=_shared_value({t.artist for t in tracks}),
            album_artist=_album_artist(tracks) or "",
            year=_shared_value({_year_of(t.year) for t in tracks}),
        )
    )
    return found


def _build_context(
    tracks: Sequence[TrackTagSnapshot],
    consistency: ConsistencyRules,
    char_rules: CharRules,
    naming: NamingRules = NamingRules(),
) -> _Context:
    """Parse every track's number and disc, and group the placed tracks by disc.

    The album is multi-disc when a usable `TPOS` names a disc other than 1 or a total
    above 1. There a track with no usable `TPOS` stays unplaced; on a
    single-disc album it is disc 1.
    """
    raw = [(t, _parse_number(t.track_raw), _parse_number(t.disc_raw)) for t in tracks]
    multi_disc = any(disc is not None and disc > 1 for _, _, disc in raw) or any(
        (_parse_total(t.disc_raw) or 1) > 1 for t in tracks
    )
    default = None if multi_disc else 1
    parsed = tuple(_Parsed(t, num, default if d is None else d) for t, num, d in raw)
    discs: dict[int, tuple[_Parsed, ...]] = {}
    for p in parsed:
        if p.disc is not None:
            discs[p.disc] = (*discs.get(p.disc, ()), p)
    unplaced = tuple(p for p in parsed if p.disc is None)
    return _Context(
        parsed,
        dict(sorted(discs.items())),
        unplaced,
        multi_disc,
        consistency,
        char_rules,
        naming,
    )


#: The tag checks in report order; `filenames` runs last with the folder names.
_TAG_CHECKS: Final[
    tuple[tuple[ConsistencyCheck, Callable[[_Context], list[_Hit]]], ...]
] = (
    (ConsistencyCheck.ARTIST_ALBUM_ARTIST, _check_artist_album_artist),
    (ConsistencyCheck.TRACK_NUMBERS, _check_track_numbers),
    (ConsistencyCheck.DISC_NUMBERS, _check_disc_numbers),
    (ConsistencyCheck.NUMBERING, _check_numbering),
    (ConsistencyCheck.ONE_ALBUM_ONE_VALUE, _check_one_album_one_value),
    (ConsistencyCheck.COMPILATION, _check_compilation),
)


# fuzz-target
def check_album_consistency(
    album_dir_name: str,
    artist_dir_name: str | None,
    tracks: Sequence[TrackTagSnapshot],
    consistency: ConsistencyRules,
    char_rules: CharRules,
    naming: NamingRules | None = None,
) -> tuple[AlbumFinding, ...]:
    """Run the seven album-wide checks over *tracks*, skipping any set to `ignore`.

    *album_dir_name* and *artist_dir_name* (None when the album has no artist folder)
    feed only the read-only folder notices.
    """
    ctx = _build_context(tracks, consistency, char_rules, naming or NamingRules())
    found: list[AlbumFinding] = []
    for check, run in _TAG_CHECKS:
        action = ctx.action(check)
        if action is not CheckAction.IGNORE:
            found.extend(
                AlbumFinding(
                    check,
                    None if h.track is None else h.track.rel_path,
                    h.frame_key,
                    h.before,
                    h.after,
                    CheckAction.REPORT if h.after is None else action,
                    h.message,
                )
                for h in run(ctx)
            )
    if ctx.action(ConsistencyCheck.FILENAMES) is not CheckAction.IGNORE:
        found.extend(
            AlbumFinding(ConsistencyCheck.FILENAMES, n.rel_path, None, *n[1:])
            for n in _check_filenames(ctx, album_dir_name, artist_dir_name)
        )
    return tuple(found)
