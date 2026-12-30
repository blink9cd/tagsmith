"""The cover before and after a run, saved in its run folder for a later look.

A reader such as the Dock window shows what a run did to the cover, long after a later
run has changed the album again, so each run keeps its own pictures: `apply` saves
``before.<ext>`` (unless it backed up a sidecar, which already holds that picture) and
``after.<ext>``, and `undo` saves ``before-undo.<ext>`` and, when no saved picture is
the restored cover, ``after-undo.<ext>``. The manifest's `media` and `undo_media` name
them; nothing here is a backup, and undo restores from none of it.

The album comes first. `apply` saves both pictures before it touches a track, so a full
disk stops the run with the album as it was, and records them only once a track or the
sidecar has changed. `undo` never fails for want of a picture: it says so and restores
the album, and it records only a cover it can prove it took away and put back. The
album's cover is the front cover most tracks carry (`ta_scan`), else its sidecar.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
import ak_album
import ak_files
import ta_hashes
import ta_image
import ta_read
import ta_scan
import ta_sidecar
import ts_manifest
from ta_layout import ART_LAYOUT
from ta_plan import ApplyPlan
from ta_sidecar import SidecarEntry, SidecarUndo
from ta_types import EXTENSIONS, AlbumArt, AlbumTags, Picture, sha256_hex
from ts_errors import TagsmithError
from ts_records import Manifest, ManifestTrack, MediaPair, OutcomeStatus
from ts_track_locator import TrackLocator, file_digests
from ts_undo import UndoReport, UndoStatus

_BEFORE: Final = "before"
_AFTER: Final = "after"
_BEFORE_UNDO: Final = "before-undo"
_AFTER_UNDO: Final = "after-undo"
#: The extension of a cover that is neither JPEG nor PNG, which must still be kept.
_OTHER_EXTENSION: Final = ".bin"
_ALL_EXTENSIONS: Final = (*EXTENSIONS.values(), _OTHER_EXTENSION)
#: What reading the album or writing a picture can raise.
_MEDIA_ERRORS: Final = (TagsmithError, OSError)


# --- Apply ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CoverChange:
    """The album's cover before a planned run and after it (None: no cover)."""

    before: bytes | None = field(repr=False)
    after: bytes | None = field(repr=False)


def _cover_of(art: AlbumArt) -> bytes | None:
    """The front cover most of *art*'s tracks carry, else its first sidecar, or None."""
    cover = ta_scan.common_cover(art)
    if cover is not None:
        return cover.data
    return next((s.data for s in art.sidecars), None)


def planned_change(art: AlbumArt, plan: ApplyPlan) -> CoverChange:
    """The cover *art* has, and the cover it will have once *plan* is written.

    A sidecar the plan writes holds the applied cover; without one, the tracks do.
    """
    before = _cover_of(art)
    if plan.sidecar is not None:
        return CoverChange(before, plan.sidecar.data)
    written = {
        w.rel_path: tuple(
            Picture(p.picture_type, p.mime, p.description, p.data) for p in w.pictures
        )
        for w in plan.writes
    }
    tracks = tuple(
        dataclasses.replace(t, pictures=written.get(t.rel_path, t.pictures))
        for t in art.tracks
    )
    return CoverChange(before, _cover_of(dataclasses.replace(art, tracks=tracks)))


def _save(run_dir: Path, stem: str, data: bytes | None) -> str | None:
    """Write *data* atomically as *stem* in *run_dir*; its name there, None for no cover."""
    if data is None:
        return None
    fmt = ta_image.sniff_format(data)
    name = f"{stem}{_OTHER_EXTENSION if fmt is None else EXTENSIONS[fmt]}"
    ak_files.write_confirmed(run_dir / name, data)
    return name


def _sidecar_backup(entries: Sequence[SidecarEntry]) -> str | None:
    """The run-folder path of the sidecar the run backed up, the target's first."""
    return next((e.backup for e in entries if e.backup is not None), None)


def save_apply_media(
    run_dir: Path, change: CoverChange, entries: Sequence[SidecarEntry]
) -> MediaPair:
    """Save *change*'s pictures in *run_dir* before the album changes; name them.

    A sidecar already backed up is the picture before, so it is named, not copied.
    """
    before = _sidecar_backup(entries) or _save(run_dir, _BEFORE, change.before)
    return MediaPair(before, _save(run_dir, _AFTER, change.after))


def _is_changed(entry: ManifestTrack) -> bool:
    """Whether the run recorded *entry*'s track as changed."""
    return entry.after is not None and entry.after.status is OutcomeStatus.CHANGED


def _changed_a_track(manifest: Manifest) -> bool:
    """Whether *manifest* records a track the run changed."""
    return any(_is_changed(t) for t in manifest.tracks)


def with_track_media(manifest: Manifest, media: MediaPair) -> Manifest:
    """*manifest* naming *media* once a track has changed, so a cut-short run does too."""
    if not _changed_a_track(manifest):
        return manifest
    return dataclasses.replace(manifest, media=media)


def with_sidecar_media(
    manifest: Manifest, media: MediaPair, name: str, entries: Sequence[SidecarEntry]
) -> Manifest:
    """*manifest* naming *media* after the run wrote sidecar *name*.

    When no track changed, a note says what did: *name* was updated if a sidecar of
    that name (in any letter case) was there before, else created.
    """
    notes = manifest.notes
    if not _changed_a_track(manifest):
        there = any(e.existed and e.name.casefold() == name.casefold() for e in entries)
        notes = (f"{'Updated' if there else 'Created'} {name}",)
    return dataclasses.replace(manifest, media=media, notes=notes)


# --- Undo ----------------------------------------------------------------------------
#
# `undo_media` pairs what the undo took away with what it put back, each proved from
# bytes. Taken away: the sidecar the run wrote, while it still holds the run's bytes,
# else the cover on the tracks that still hold the run's bytes. Put back: when the undo
# changed a sidecar, the album's cover before the run; else the cover on the tracks it
# restored. A side that cannot be proved leaves the whole pair out.


@dataclass(frozen=True)
class PreUndo:
    """The saved picture of the cover an undo is about to take away.

    *kept* is True when an earlier undo of the run, cut short, had already saved it, and
    *settled* when that undo was also done with a sidecar. *error* says why the picture
    could not be saved.
    """

    path: str = ""
    kept: bool = False
    settled: bool = False
    error: str | None = None


def _describe(error: Exception) -> str:
    """*error* as one line for the report."""
    return f"{type(error).__name__}: {error}"


def _cover_on(album: Path, paths: Iterable[Path]) -> bytes | None:
    """The front cover most of the tracks at *paths* carry, or None."""
    tracks = tuple(ta_read.read_track(album, path)[0] for path in paths)
    return _cover_of(AlbumArt(album, tracks, (), AlbumTags("", "", None, 0)))


def _run_sidecar(album: Path, entries: Sequence[SidecarEntry]) -> bytes | None:
    """The sidecar the run wrote, if it is there for this undo to take away.

    A failed or cut-short run leaves the old sidecar, and one that already held the
    run's bytes before it proves nothing, so some sidecar must be as the run left it
    and not as the run found it.
    """
    now = {e.name: ta_read.read_sidecar(album / e.name) for e in entries}
    sha = {name: None if d is None else sha256_hex(d) for name, d in now.items()}
    written = any(
        not e.undone and sha[e.name] == e.sha256_after != e.sha256_before
        for e in entries
    )
    if not written:
        return None
    return next(
        (now[e.name] for e in entries if sha[e.name] == e.sha256_after is not None),
        None,
    )


def _run_tracks(album: Path, run_dir: Path, manifest: Manifest) -> list[Path]:
    """The tracks not yet undone that hold the very bytes the run wrote."""
    after = ta_hashes.read_after(run_dir)
    locator = TrackLocator(album, manifest.tracks)
    found: list[Path] = []
    for entry in manifest.tracks:
        if entry.before is None or entry.undone:
            continue
        path = album / locator.rel_of(entry)
        digests = file_digests(path)
        if digests is not None and digests[0] == after.get(entry.path):
            found.append(path)
    return found


def _kept_picture(run_dir: Path) -> str | None:
    """The pre-undo picture an earlier undo of the run saved, or None; never a link."""
    names = (f"{_BEFORE_UNDO}{ext}" for ext in _ALL_EXTENSIONS)
    paths = (run_dir / name for name in names)
    return next((p.name for p in paths if p.is_file() and not p.is_symlink()), None)


def save_pre_undo(album: Path, run_dir: Path, manifest: Manifest) -> PreUndo | None:
    """Save the run's cover before an undo takes it away; None when it takes none away.

    None too when the undo is recorded already. A picture an earlier, cut-short undo
    saved is kept: it shows the whole run's cover, and fewer tracks hold that by now.
    Never raises for a picture it cannot read or save, so the undo goes on.
    """
    if manifest.undo_media is not None:
        return None
    try:
        entries = ta_sidecar.read_record(run_dir)
        kept = _kept_picture(run_dir)
        if kept is not None:
            return PreUndo(kept, kept=True, settled=any(e.undone for e in entries))
        cover = _run_sidecar(album, entries)
        if cover is None:
            cover = _cover_on(album, _run_tracks(album, run_dir, manifest))
        name = _save(run_dir, _BEFORE_UNDO, cover)
        return None if name is None else PreUndo(name)
    except _MEDIA_ERRORS as error:
        return PreUndo(error=_describe(error))


def _restored_tracks(
    album: Path, manifest: Manifest, pre: PreUndo, undo: UndoReport
) -> list[Path]:
    """The tracks the undo put back that still hold their bytes from before the run.

    With a picture kept from an earlier undo, the tracks that one put back count too.
    """
    status = {r.path: r.status for r in undo.results}
    locator = TrackLocator(album, manifest.tracks)
    found: list[Path] = []
    for entry in manifest.tracks:
        now = status.get(entry.path)
        earlier = pre.kept and now is UndoStatus.ALREADY_UNDONE and _is_changed(entry)
        if entry.before is None or not (now is UndoStatus.UNDONE or earlier):
            continue
        track_path = album / locator.rel_of(entry)
        digests = file_digests(track_path)
        if digests is not None and digests[0] == entry.before.file_sha256_before:
            found.append(track_path)
    return found


@dataclass(frozen=True)
class _Earlier:
    """The album's cover before the run: the saved picture of it, if any, and its bytes."""

    saved: str | None
    data: bytes | None = field(repr=False)


def _earlier_cover(album: Path, run_dir: Path, manifest: Manifest) -> _Earlier:
    """The album's cover before the run, once its undo is whole.

    The run's own `media.before`, or for a run made before that was recorded, its
    sidecar backup, else what the tracks now carry.
    """
    saved = _sidecar_backup(ta_sidecar.read_record(run_dir))
    if manifest.media is not None:
        saved = manifest.media.before
    if saved is not None:
        path = ak_files.inside_run_folder(run_dir, saved)
        return _Earlier(saved, ak_files.read_regular(path, follow=False))
    if manifest.media is not None:
        return _Earlier(None, None)
    return _Earlier(
        None, _cover_on(album, ak_album.discover_tracks(album, ART_LAYOUT).tracks)
    )


def _undo_pair(
    album: Path, run_dir: Path, pre: PreUndo, tracks: UndoReport, sidecars: SidecarUndo
) -> MediaPair | None:
    """What a whole undo took away and put back; None when that cannot be proved."""
    manifest = ts_manifest.read_manifest(run_dir)
    earlier = _earlier_cover(album, run_dir, manifest)
    cover = earlier.data
    if not sidecars.changed:
        restored = _restored_tracks(album, manifest, pre, tracks)
        if not restored:
            return None
        on_tracks = _cover_on(album, restored)
        if on_tracks is not None:
            cover = on_tracks
        elif cover is None and manifest.media is None:
            return None  # bare tracks, perhaps beside a sidecar the run never recorded
        if pre.settled and cover != earlier.data:
            return None  # the earlier undo may have put back a differing sidecar
    if cover == earlier.data and earlier.saved is not None:
        return MediaPair(pre.path, earlier.saved)
    return MediaPair(pre.path, _save(run_dir, _AFTER_UNDO, cover))


def record_undo_media(
    album: Path,
    run_dir: Path,
    pre: PreUndo | None,
    tracks: UndoReport,
    sidecars: SidecarUndo,
    *,
    whole: bool,
) -> str | None:
    """Record the run's `undo_media` once its undo is *whole*; why it could not, or None.

    An undo that put nothing back drops the picture it saved, since the album may change
    before the next try. One that did, but is not whole, keeps it for that try and
    records nothing yet.
    """
    if pre is None:
        return None
    if pre.error is not None:
        return pre.error
    restored = tracks.undone_count > 0 or sidecars.changed
    try:
        if not restored and not pre.kept:
            (run_dir / pre.path).unlink(missing_ok=True)
        elif whole:
            pair = _undo_pair(album, run_dir, pre, tracks, sidecars)
            if pair is not None:
                manifest = ts_manifest.read_manifest(run_dir)
                ts_manifest.write_manifest(
                    run_dir, dataclasses.replace(manifest, undo_media=pair)
                )
    except _MEDIA_ERRORS as error:
        return _describe(error)
    return None
