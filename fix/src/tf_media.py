"""What each half's run did, read back for the fix record: changes, notes, and pictures.

The halves record what they did in their own manifests, in plain English (`ts_changes`),
and the art half saves the cover before and after in its run folder (`ta_media`). A
reader of the fix record looks inside the fix's own folder only, so `RunDetails` copies
the words into the record and takes the pictures in as ``before.<ext>`` and
``after.<ext>``, by hard link where it can. Nothing rewrites a picture in place under
either name: every write in both halves replaces the name, and prune and accept only
remove it, so the shared bytes stay as they are.

The album has already changed by the time these are read, so nothing here fails the fix:
a run that cannot be read leaves its details out, and `RunDetails.problems` says why.
"""

from __future__ import annotations

import contextlib
import dataclasses
import errno
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Final

import tf_located  # noqa: F401 - puts both halves and the shared libraries on sys.path
import ak_files
import ak_run_folders
import ta_image
import ta_plan_fixes
import tf_record
import ts_manifest
from ak_errors import AlbumKitError
from ak_files import OutsideRunFolderError
from ak_layout import ToolLayout
from ta_layout import ART_LAYOUT
from ta_scan import AlbumScan
from ta_types import IMAGE_LIMIT_BYTES, ArtError
from tf_record import FixRecord, FixTrack
from ts_changes import format_art_changes, format_off_square
from ts_layout import TAGSMITH_LAYOUT
from ts_records import Manifest, ManifestTrack, MediaPair

#: The pictures' names in the fix's folder, before the extension each already has.
BEFORE: Final = "before"
AFTER: Final = "after"
#: The art verdict shown for a changed track whose cover lost only its metadata.
METADATA_REMOVED: Final = "metadata removed"
_STRIPPED: Final = format_art_changes((ta_plan_fixes.METADATA_STRIPPED,))
#: Allowed lowercase image extensions when copying cover art into a fix record.
_ALLOWED_IMAGE_SUFFIXES: Final = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}
)
#: What reading a run or taking a picture can raise; `ValueError` covers text that
#: UTF-8, and so the record, cannot hold.
_READ_ERRORS: Final = (AlbumKitError, OSError, ValueError)


@dataclass(frozen=True)
class HalfDetails:
    """What one half's run tells the record; all empty for a step that made no run."""

    run_id: str | None = None
    changes: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    notes: tuple[str, ...] = ()
    media: MediaPair | None = None
    problem: str | None = None
    errors: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))


def off_square_text(scan: AlbumScan) -> str | None:
    """How far *scan*'s cover is from square; None when square, unmeasured, or missing."""
    info = scan.info
    return None if info is None else format_off_square(info.width, info.height)


def _picture_source(art_dir: Path, relative: str) -> Path:
    """*relative* in *art_dir*; refused when a link stands anywhere on the way."""
    source = ak_files.inside_run_folder(art_dir, relative)
    if source != Path(os.path.realpath(art_dir)) / relative:
        raise OutsideRunFolderError(f"{relative} is reached through a link")
    return source


def _hard_link(source: Path, target: Path) -> bool:
    """Whether *target* is now a second name of the regular file *source*.

    A name already at *target* is never replaced here, nor written through.
    """
    looked = os.lstat(source)
    if not stat.S_ISREG(looked.st_mode):
        return False
    try:
        os.link(source, target)
    except OSError:  # taken already, or a file system without hard links
        return False
    # The very file looked at, not one swapped in under its name since.
    return os.path.samestat(looked, os.lstat(target))


def take_picture(art_dir: Path, relative: str, run_dir: Path, stem: str) -> str:
    """Put *art_dir*'s picture *relative* in *run_dir* as *stem*; its name there.

    Hard-linked, else copied with a read that follows no link and a write that replaces
    whatever holds the name (`ak_files.write_confirmed`), never writing through it.
    """
    source = _picture_source(art_dir, relative)
    suffix = PurePosixPath(relative).suffix.lower()
    if suffix not in _ALLOWED_IMAGE_SUFFIXES:
        raise ValueError(f"unsupported picture suffix: {relative!r}")
    target = run_dir / f"{stem}{suffix}"
    if not _hard_link(source, target):
        data = ak_files.read_regular(source, IMAGE_LIMIT_BYTES + 1, follow=False)
        if len(data) > IMAGE_LIMIT_BYTES:
            raise OSError(errno.EFBIG, "the picture is too large to copy", relative)
        ak_files.write_confirmed(target, data)
    return target.name


def _take_pair(art_dir: Path, media: MediaPair, run_dir: Path) -> MediaPair:
    """*media* with each picture taken into *run_dir*; a side with no cover stays None."""
    before = (
        None
        if media.before is None
        else take_picture(art_dir, media.before, run_dir, BEFORE)
    )
    try:
        after = (
            None
            if media.after is None
            else take_picture(art_dir, media.after, run_dir, AFTER)
        )
    except Exception:
        if before is not None:
            with contextlib.suppress(OSError):
                (run_dir / before).unlink()
        raise
    return MediaPair(before, after)


def _picture_bytes(run_dir: Path, name: str) -> bytes:
    """The picture *name* that `take_picture` put in *run_dir*."""
    return ak_files.read_regular(run_dir / name, IMAGE_LIMIT_BYTES + 1, follow=False)


def _one_if_unchanged(run_dir: Path, media: MediaPair) -> MediaPair:
    """*media* naming its after on both sides when both show the very same picture.

    That is how the record says the run rewrote the file and left the picture alone.
    Two pictures that cannot be compared stay a pair, which claims nothing.
    """
    if media.before is None or media.after is None:
        return media
    try:
        same = ta_image.same_pixels(
            _picture_bytes(run_dir, media.before), _picture_bytes(run_dir, media.after)
        )
    except (ArtError, OSError):
        return media
    return MediaPair(media.after, media.after) if same else media


def _refuse_unwritable(manifest: Manifest) -> None:
    """Raise `ValueError` when *manifest*'s words or track paths hold non-UTF-8 text."""
    paths = (
        (t.path,) if t.renamed_to is None else (t.path, t.renamed_to)
        for t in manifest.tracks
    )
    changes = (t.after.changes for t in manifest.tracks if t.after is not None)
    errors = (
        (t.after.error,)
        for t in manifest.tracks
        if t.after is not None and t.after.error is not None
    )
    for lines in (manifest.notes, *paths, *changes, *errors):
        "".join(lines).encode()


def _listed_as(track: ManifestTrack, *, renamed: bool) -> str:
    """The path the fix record lists *track* by: its new name only once *renamed*."""
    return track.renamed_to or track.path if renamed else track.path


def read_half(
    album: Path, layout: ToolLayout, run_id: str, run_dir: Path, *, renamed: bool
) -> HalfDetails:
    """What run *run_id* of *layout*'s half did, its pictures taken into *run_dir*.

    *renamed* is whether the fix record already lists tracks by their new names. A
    manifest that cannot be read gives no details, and pictures that cannot both be
    taken give no pair, since a None side would say there was no cover.
    """
    try:
        half_dir = ak_run_folders.select_run(album, run_id, layout)
        manifest = ts_manifest.read_manifest(half_dir)
        _refuse_unwritable(manifest)
    except _READ_ERRORS as error:
        return HalfDetails(run_id, problem=_problem(layout, run_id, error))
    details = HalfDetails(
        run_id,
        {
            _listed_as(track, renamed=renamed): track.after.changes
            for track in manifest.tracks
            if track.after is not None
        },
        manifest.notes,
        errors={
            _listed_as(track, renamed=renamed): track.after.error
            for track in manifest.tracks
            if track.after is not None and track.after.error
        },
    )
    if manifest.media is None:
        return details
    try:
        media = _one_if_unchanged(
            run_dir, _take_pair(half_dir, manifest.media, run_dir)
        )
    except _READ_ERRORS as error:
        return dataclasses.replace(details, problem=_problem(layout, run_id, error))
    return dataclasses.replace(details, media=media)


def _problem(layout: ToolLayout, run_id: str, error: Exception) -> str:
    """One line saying the record lacks details of a run, and why."""
    folder = f"{layout.run_folder_name}/{run_id}/"
    return f"the record lacks details of {folder}: {error}"


@dataclass
class RunDetails:
    """Both halves' details for the fix record in *run_dir*, each run read once."""

    album: Path
    run_dir: Path
    tags: HalfDetails = field(default_factory=HalfDetails)
    art: HalfDetails = field(default_factory=HalfDetails)

    @staticmethod
    def _is_new(known: HalfDetails, run_id: str | None) -> bool:
        """Whether *run_id* is a run that *known* is not the details of."""
        return run_id is not None and run_id != known.run_id

    def has_unread(self, record: FixRecord) -> bool:
        """Whether *record* names a run `fill` has yet to read."""
        return self._is_new(self.tags, record.tags_run) or self._is_new(
            self.art, record.art_run
        )

    def _read(
        self, known: HalfDetails, layout: ToolLayout, run_id: str | None, renamed: bool
    ) -> HalfDetails:
        """*known* when it is already run *run_id*'s, else that run's details."""
        if run_id is None or not self._is_new(known, run_id):
            return known
        return read_half(self.album, layout, run_id, self.run_dir, renamed=renamed)

    def fill(self, record: FixRecord, *, renamed: bool) -> FixRecord:
        """*record* with what the runs it names did, each new run read first."""
        self.tags = self._read(self.tags, TAGSMITH_LAYOUT, record.tags_run, renamed)
        self.art = self._read(self.art, ART_LAYOUT, record.art_run, renamed)
        return self.with_known(record)

    def with_known(self, record: FixRecord) -> FixRecord:
        """*record* with what the runs read so far did: tag changes first, then art's.

        A run not made or not read yet adds nothing: no changes, notes, or pictures.
        """
        tracks = tuple(self._fill_track(track) for track in record.tracks)
        return dataclasses.replace(
            record,
            tracks=tracks,
            notes=(*self.tags.notes, *self.art.notes),
            media=self.art.media,
        )

    def _fill_track(self, track: FixTrack) -> FixTrack:
        """Merge manifest changes, art word, and errors onto *track*."""
        tags_word = track.tags
        art_raw = track.art
        outcome = track.outcome
        error = track.error
        if error is None:
            tags_err = self.tags.errors.get(track.path)
            art_err = self.art.errors.get(track.path)
            error = tf_record.combine_track_errors(tags_err, art_err)
            backfilled = False
            if tags_err and tags_word == tf_record.NOT_REACHED:
                tags_word = "error"
                backfilled = True
            if art_err and art_raw == tf_record.NOT_REACHED:
                art_raw = "error"
                backfilled = True
            if backfilled:
                outcome = tf_record.more_notable(tags_word, art_raw)
        art_word = art_raw if art_raw != track.art else self._art_word(track)
        return dataclasses.replace(
            track,
            tags=tags_word,
            art=art_word,
            outcome=outcome,
            changes=(
                *self.tags.changes.get(track.path, ()),
                *self.art.changes.get(track.path, ()),
            ),
            error=error,
        )

    def _art_word(self, track: FixTrack) -> str:
        """*track*'s art verdict, or `METADATA_REMOVED` for a change of only that."""
        only = self.art.changes.get(track.path) == _STRIPPED
        return METADATA_REMOVED if only and track.art == "changed" else track.art

    @property
    def problems(self) -> tuple[str, ...]:
        """Why a run's details are missing from the record, one line for each run."""
        return tuple(
            half.problem for half in (self.tags, self.art) if half.problem is not None
        )
