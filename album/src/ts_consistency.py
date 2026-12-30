"""Album-level orchestrator for tagsmith's twelve Entry 1B consistency checks.

`plan_album_consistency` reads each track's ID3v2 tag (untranslated, so legacy
ID3v2.3 date frames survive), its `TagSections` and raw tail, then combines:

1. the per-track text checks (`ts_text_checks`), run on values that already carry the
   Entry 1A character folds (every frame read here is hard-protected in
   `ts_fields.PROTECTED_FRAMES`, so Entry 1A never removes one);
2. the album-wide checks (`ts_album_checks`), run on snapshots holding the text fixes.
   When `artist_album_artist` rewrites `TPE1`, the album checks run a second (and last)
   time on snapshots holding that target too, so planned filenames and the `TCMP`
   decision use the final tags (ruling R14); any finding the second pass would only
   reveal after the write is left for the next apply;
3. the `tag_versions` plan (`ts_tag_version`).

The result is one `TrackConsistencyPlan` per track (frame updates, the tag-version
plan, an optional in-place rename) plus album-level notices. Only `fix` actions ever
become writes; `report` and `ignore` never do. Renames pass a collision pre-flight
(`drop_colliding_renames`, ruling R4) before they are planned. Reads files and folder
listings; never writes.
"""

from __future__ import annotations

import dataclasses
import os
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final, Protocol

from mutagen import MutagenError
from mutagen.id3 import ID3, ID3NoHeaderError

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ts_inflate
from ak_files import open_regular
from ts_album_checks import AlbumFinding, TrackTagSnapshot, check_album_consistency
from ts_chars import TextCheck
from ts_consistency_rules import CheckAction, ConsistencyCheck
from ts_errors import TagSliceError
from ts_rules import Rules
from ts_tag_slice import TagSections, read_tail_bytes, scan_sections
from ts_tag_version import TagVersionPlan, plan_tag_version
from ts_text_checks import WHITESPACE_FRAMES, TextCheckFinding, check_track_text

#: Joins a multi-valued frame's values into one comparable snapshot string.
MULTI_VALUE_JOIN: Final = " / "
#: Numeric pair frames (`N/T`) that must not join multiple values with ``/``.
_PAIR_FRAMES: Final = frozenset({"TRCK", "TPOS"})
#: Separator for multi-valued `TRCK`/`TPOS` frames so they never fake an `N/T` pair.
_PAIR_MULTI_JOIN: Final = ", "
#: Frames the album checks read, beyond the text-checked ones.
_ALBUM_ONLY_FRAMES: Final = ("TRCK", "TPOS", "TCMP")
#: The `tag_versions` finding for an APEv2 tail the filter cannot parse.
UNPARSEABLE_APE: Final = "APEv2 tail unparseable: left as is"
#: Date frames the album checks read for the year, in order of preference.
_YEAR_FRAMES: Final = ("TDRC", "TYER")


class InspectedTrack(Protocol):
    """The Entry 1A plan fields this module reads (a `ts_inspect.TrackPlan` fits)."""

    @property
    def path(self) -> Path:
        """Absolute path of the track."""

    @property
    def changed_checks(self) -> tuple[TextCheck, ...]:
        """Entry 1A character folds that change a value."""


@dataclass(frozen=True)
class FrameUpdate:
    """One planned frame write: set *after* as the only value, or remove the frame."""

    frame_key: str
    before: str
    after: str
    remove: bool = False

    def describe(self) -> str:
        """Return a one-line description for reports and the manifest."""
        if self.remove:
            return f"{self.frame_key}: removed (was {self.before!r})"
        return f"{self.frame_key}: {self.before!r} -> {self.after!r}"


@dataclass(frozen=True)
class TrackConsistencyPlan:
    """One track's Entry 1B findings and the writes its `fix` actions plan.

    `rename_to` is a bare filename in the track's own folder (None: no rename).
    `write_tag_version` is True only under `tag_versions = "fix"` with work to do.
    """

    path: Path
    rel_path: str
    text_findings: tuple[TextCheckFinding, ...] = ()
    album_findings: tuple[AlbumFinding, ...] = ()
    tag_version: TagVersionPlan = TagVersionPlan()
    write_tag_version: bool = False
    updates: tuple[FrameUpdate, ...] = ()
    rename_to: str | None = None

    @property
    def needs_write(self) -> bool:
        """Return True when applying this plan changes the file or its name."""
        return bool(self.updates or self.write_tag_version or self.rename_to)


@dataclass(frozen=True)
class AlbumConsistencyPlan:
    """Every track's plan, every album finding, and the album-level notices.

    `findings` holds all album-check findings in check order (folder notices
    included, refused renames demoted to `report`); `notices` holds one line per
    finding with no track (`rel_path is None`) plus one per refused rename.
    """

    tracks: tuple[TrackConsistencyPlan, ...]
    findings: tuple[AlbumFinding, ...] = ()
    notices: tuple[str, ...] = ()

    @property
    def needs_write(self) -> bool:
        """Return True when any track's plan writes."""
        return any(track.needs_write for track in self.tracks)

    @property
    def renames(self) -> tuple[tuple[str, str], ...]:
        """Return each planned rename as (album-relative path, new filename)."""
        return tuple(
            (t.rel_path, t.rename_to) for t in self.tracks if t.rename_to is not None
        )


@dataclass(frozen=True)
class _TrackRead:
    """One track as read from disk: its tag, slice, tail, and checked values."""

    plan: InspectedTrack
    rel_path: str
    id3: ID3
    slice_info: TagSections
    tail: bytes
    values: dict[str, str]
    text_findings: tuple[TextCheckFinding, ...]


def artist_folder_name(album: Path) -> str | None:
    """Return the name of *album*'s parent folder, or None when it has none."""
    return album.parent.name or None


def _load_id3(path: Path) -> ID3:
    """Load *path*'s ID3v2 tag untranslated; a file with no tag reads as empty."""
    try:
        with open_regular(path, "rb") as handle:
            return ID3(handle, translate=False, load_v1=False)
    except ID3NoHeaderError:
        return ID3()
    except MutagenError as error:
        raise TagSliceError(f"{path.name}: unreadable ID3 tag: {error}") from error


def _frame_values(id3: ID3, key: str) -> list[str] | None:
    """Return the text values of frame *key*, or None when it is absent."""
    frames = id3.getall(key)
    return [str(value) for value in frames[0].text] if frames else None


def _disk_values(id3: ID3, plan: InspectedTrack) -> dict[str, str]:
    """Read each checked frame as one string, with the Entry 1A folds applied.

    The Entry 1A folds apply first because `ts_apply` writes them first, so every
    check sees the value the file will hold before any Entry 1B write.
    """
    folds = {(c.frame_key, c.before): c.after for c in plan.changed_checks}
    values: dict[str, str] = {}
    for key in (*WHITESPACE_FRAMES, *_ALBUM_ONLY_FRAMES, *_YEAR_FRAMES):
        texts = _frame_values(id3, key)
        if texts is not None:
            folded = [folds.get((key, text), text) for text in texts]
            joiner = _PAIR_MULTI_JOIN if key in _PAIR_FRAMES else MULTI_VALUE_JOIN
            values[key] = joiner.join(folded)
    return values


def _single_valued(id3: ID3, values: Mapping[str, str]) -> dict[str, str]:
    """Return the text-checkable frames: present and single-valued."""
    single = {}
    for key in WHITESPACE_FRAMES:
        texts = _frame_values(id3, key)
        if key in values and texts is not None and len(texts) == 1:
            single[key] = values[key]
    return single


def _read_track(album: Path, plan: InspectedTrack, rules: Rules) -> _TrackRead:
    """Read one track and run its text checks; `values` carries the fixes."""
    ts_inflate.install()
    slice_info = scan_sections(plan.path)
    tail = read_tail_bytes(plan.path, slice_info)
    id3 = _load_id3(plan.path)
    values = _disk_values(id3, plan)
    checked = _single_valued(id3, values)
    findings = check_track_text(checked, rules.consistency, rules.capitalization)
    for finding in findings:
        if finding.action is CheckAction.FIX:
            values[finding.frame_key] = finding.after
    return _TrackRead(
        plan=plan,
        rel_path=plan.path.relative_to(album).as_posix(),
        id3=id3,
        slice_info=slice_info,
        tail=tail,
        values=values,
        text_findings=findings,
    )


def _snapshot(read: _TrackRead) -> TrackTagSnapshot:
    """Build the album checks' view of one track from its text-fixed values."""
    value = read.values.get
    return TrackTagSnapshot(
        rel_path=read.rel_path,
        filename=read.plan.path.name,
        title=value("TIT2", ""),
        artist=value("TPE1", ""),
        album_artist=value("TPE2", ""),
        album=value("TALB", ""),
        track_raw=value("TRCK", ""),
        disc_raw=value("TPOS", ""),
        year=value("TDRC", value("TYER", "")),
        genre=value("TCON", ""),
        compilation=value("TCMP", ""),
        sort_album=value("TSOA"),
        sort_artist=value("TSOP"),
        sort_album_artist=value("TSO2"),
        sort_title=value("TSOT"),
    )


def _run_album_checks(
    album: Path, snapshots: Sequence[TrackTagSnapshot], rules: Rules
) -> tuple[AlbumFinding, ...]:
    """Run the album checks, re-running once on aligned artists (ruling R14)."""

    def run(tracks: Sequence[TrackTagSnapshot]) -> tuple[AlbumFinding, ...]:
        """Run the album checks over *tracks* for this album's folders."""
        return check_album_consistency(
            album.name,
            artist_folder_name(album),
            tracks,
            rules.consistency,
            rules.characters,
            rules.naming,
        )

    first = run(snapshots)
    aligned = {
        f.rel_path: f.after
        for f in first
        if f.check is ConsistencyCheck.ARTIST_ALBUM_ARTIST
        and f.action is CheckAction.FIX
        and f.after is not None
    }
    if not aligned:
        return first
    second = run(
        [
            dataclasses.replace(s, artist=aligned.get(s.rel_path, s.artist))
            for s in snapshots
        ]
    )
    artist_check = ConsistencyCheck.ARTIST_ALBUM_ARTIST
    return (
        *(f for f in first if f.check is artist_check),
        *(f for f in second if f.check is not artist_check),
    )


def _rename_target(finding: AlbumFinding) -> str | None:
    """Return the filename a finding plans to rename to, or None."""
    planned = (
        finding.check is ConsistencyCheck.FILENAMES
        and finding.action is CheckAction.FIX
        and finding.after is not None
    )
    return finding.after if planned else None


def _name_key(path: str) -> str:
    """Return *path* NFC-normalized and casefolded, the key two names collide on."""
    return unicodedata.normalize("NFC", path).casefold()


def drop_colliding_renames(
    renames: Mapping[str, str], existing: Iterable[str]
) -> tuple[dict[str, str], tuple[str, ...]]:
    """Keep only renames whose target collides with nothing (ruling R4).

    *renames* maps an album-relative track path to its new filename in the same
    folder; *existing* lists the album-relative paths already present. A target
    collides, ignoring case and Unicode normalization (NFC, ruling R26, since an NFD
    filesystem returns decomposed names), with another planned target or with any
    existing path
    other than the track's own (so a case-only rename of a track is kept). Every
    existing file counts, even one that is itself being renamed away, because the
    renames run one at a time. Returns the kept renames and one notice per refusal.
    """
    targets = {
        rel: PurePosixPath(rel).with_name(name).as_posix()
        for rel, name in renames.items()
    }
    claimed: dict[str, int] = {}
    for target in targets.values():
        claimed[_name_key(target)] = claimed.get(_name_key(target), 0) + 1
    present = {_name_key(path) for path in existing}
    kept: dict[str, str] = {}
    notices: list[str] = []
    for rel, target in targets.items():
        folded = _name_key(target)
        if claimed[folded] > 1:
            why = "another planned rename"
        elif folded in present and folded != _name_key(rel):
            why = "an existing file"
        else:
            kept[rel] = renames[rel]
            continue
        notices.append(
            f"filenames: rename refused for {rel}: {target} collides with {why}"
        )
    return kept, tuple(notices)


def _existing_paths(album: Path, rel_paths: Iterable[str]) -> list[str]:
    """List the album-relative paths in every folder holding one of *rel_paths*."""
    folders = sorted({PurePosixPath(rel).parent for rel in rel_paths})
    return [
        (folder / name).as_posix()
        for folder in folders
        for name in os.listdir(album / folder)
    ]


def _demote(finding: AlbumFinding, refused: set[str]) -> AlbumFinding:
    """Turn a refused rename back into a report; leave every other finding alone."""
    if _rename_target(finding) is not None and finding.rel_path in refused:
        return dataclasses.replace(finding, action=CheckAction.REPORT)
    return finding


def _notice(finding: AlbumFinding) -> str:
    """Format an album-level finding (no track) as one notice line.

    The finding's value is appended after a colon unless the finding says its message
    already names it (the album folder notice), so that value is never repeated.
    """
    head = f"{finding.check.value}: {finding.message}"
    if not finding.before or finding.message_names_before:
        return head
    return f"{head}: {finding.before}"


def _updates(
    read: _TrackRead, findings: Iterable[AlbumFinding]
) -> tuple[FrameUpdate, ...]:
    """Merge the text fixes and this track's album fixes into frame updates.

    Album fixes come last, so they win over a text fix of the same frame. Every
    target differs from the value its check read; `ts_apply` still skips an update
    the file already holds. An empty target removes the frame (a `TCMP` clear, or a
    frame holding only whitespace).
    """
    targets: dict[str, str] = {
        f.frame_key: f.after for f in read.text_findings if f.action is CheckAction.FIX
    }
    for f in findings:
        if (
            f.frame_key is not None
            and f.after is not None
            and f.action is CheckAction.FIX
        ):
            targets[f.frame_key] = f.after
    updates = []
    for key, after in targets.items():
        disk = _frame_values(read.id3, key)
        shown = MULTI_VALUE_JOIN.join(disk) if disk is not None else ""
        updates.append(FrameUpdate(key, shown, after, remove=after == ""))
    return tuple(updates)


def _version_plan(read: _TrackRead, action: CheckAction) -> TagVersionPlan:
    """Plan `tag_versions`, leaving an APEv2 tail the strict parser rejects as is.

    `scan_sections` accepts any tail with a sane APEv2 footer, while the filter parses
    every item. A tail it cannot parse is planned as if absent (so a `fix` still
    upgrades the tag and strips ID3v1, and `ts_apply` keeps the APEv2 bytes) and
    reported, so one odd track never stops the album.
    """
    try:
        return plan_tag_version(read.id3, read.slice_info, read.tail, action)
    except TagSliceError:
        no_ape = dataclasses.replace(read.slice_info, has_ape=False)
        version = plan_tag_version(read.id3, no_ape, read.tail, action)
    findings = (*version.findings, UNPARSEABLE_APE)
    return dataclasses.replace(version, findings=findings)


def _track_plan(
    read: _TrackRead, findings: tuple[AlbumFinding, ...], rules: Rules
) -> TrackConsistencyPlan:
    """Assemble one track's plan from its read state and album findings."""
    action = rules.consistency.actions[ConsistencyCheck.TAG_VERSIONS]
    version = _version_plan(read, action)
    own = tuple(f for f in findings if f.rel_path == read.rel_path)
    rename = next((t for f in own if (t := _rename_target(f)) is not None), None)
    writable = (
        version.needs_v24_upgrade
        or version.consolidate_date is not None
        or bool(version.remove_legacy_date_frames)
        or version.consolidate_genres is not None
        or version.strip_id3v1
        or version.filter_ape
    )
    return TrackConsistencyPlan(
        path=read.plan.path,
        rel_path=read.rel_path,
        text_findings=read.text_findings,
        album_findings=own,
        tag_version=version,
        write_tag_version=action is CheckAction.FIX and writable,
        updates=_updates(read, own),
        rename_to=rename,
    )


def plan_album_consistency(
    album: Path, track_plans: Sequence[InspectedTrack], rules: Rules
) -> AlbumConsistencyPlan:
    """Plan all twelve consistency checks for the tracks of *album*.

    *track_plans* are the Entry 1A plans (`ts_inspect.inspect_track`) of the album's
    tracks, every one under *album*. Raises `TagSliceError` on an unreadable tag or a
    malformed tail, as `inspect_track` does.
    """
    reads = [_read_track(album, plan, rules) for plan in track_plans]
    findings = _run_album_checks(album, [_snapshot(r) for r in reads], rules)
    planned = {
        f.rel_path: target
        for f in findings
        if f.rel_path is not None and (target := _rename_target(f)) is not None
    }
    existing = _existing_paths(album, planned)
    kept, refusals = drop_colliding_renames(planned, existing)
    refused = set(planned) - set(kept)
    final = tuple(_demote(f, refused) for f in findings)
    notices = tuple(_notice(f) for f in final if f.rel_path is None)
    return AlbumConsistencyPlan(
        tracks=tuple(_track_plan(r, final, rules) for r in reads),
        findings=final,
        notices=(*notices, *refusals),
    )
