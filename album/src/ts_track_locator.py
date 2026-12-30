"""Find where a backed-up track is now, for an undo that a crash or a hand interrupted.

An Entry 1B apply may move a track (`ManifestTrack.renamed_to`), and a crash can leave
the move unrecorded, or an undo can stop between restoring and moving back. Ruling R21
fixes the order `TrackLocator.locate` checks, for a track with a backup that is not yet
undone:

1. the original path already holds the pre-write bytes: nothing to restore (`RESTORED`,
   naming any file still at `renamed_to` as a leftover);
2. the recorded `renamed_to` file holds the backed-up audio (`RENAMED`);
3. a file sits at the original path (`IN_PLACE`; the restore refuses it if its audio
   changed), unless another entry was renamed onto that name: that file is the other
   track's, so this one goes on to the scan;
4. otherwise, only for an entry with no recorded outcome (`after` is None: a crash
   between the move and its record), the folder's `.mp3` files that no entry of the
   run claims (as its `path` or `renamed_to`) are scanned for the backed-up audio:
   none is `MISSING`; one is `FOUND`, unless another track of the run shares that
   audio (a clean track's file is read for it), which makes it `AMBIGUOUS` like
   several matches (a silent pregap or filler track is common). An entry whose
   outcome was recorded is `MISSING` without a scan, since its move, if any, is
   recorded too; a scan could adopt an unrelated file holding the same audio.

Check 1 runs before check 2 so that an identical leftover copy is recognized rather than
moved over the restored track. A case-only rename on a case-insensitive filesystem
reaches one file under both names; it is always `RENAMED`, so the name is put back.
Reading a candidate that is unreadable, a link, or not an MP3 counts as no match, so
locating never raises.

Each entry is located once, before any restore (`ak_undo` selects tracks by these
paths up front, so they must stay stable). A restore cannot change another entry's
answer: it writes only its own entry's claimed names and an unclaimed file holding
its own audio, which no other entry may match. Reads only; never writes.
"""

from __future__ import annotations

import functools
import os
import stat
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
import ts_tag_slice
from ts_errors import TagSliceError
from ts_records import ManifestTrack, TrackBefore

#: Suffix of the files a folder scan considers, compared ignoring case.
_MP3_SUFFIX: Final = ".mp3"


def _norm_key(name: str) -> str:
    """Normalize *name* with NFC + casefold for cross-platform filename comparison."""
    return unicodedata.normalize("NFC", name).casefold()


class LocationKind(StrEnum):
    """How undo reaches a track (see the module docstring for the order)."""

    RECORDED = "recorded"
    RESTORED = "restored"
    RENAMED = "renamed"
    IN_PLACE = "in place"
    FOUND = "found"
    AMBIGUOUS = "ambiguous"
    MISSING = "missing"


@dataclass(frozen=True)
class Location:
    """Where undo checks and restores a track: an album-relative path and its kind.

    `leftover` names a file still at `renamed_to` beside an already restored track;
    `candidates` lists, for `AMBIGUOUS`, every unclaimed file holding the audio.
    """

    rel: str
    kind: LocationKind
    leftover: str | None = None
    candidates: tuple[str, ...] = ()


def file_digests(path: Path) -> tuple[str, str] | None:
    """Return (file SHA-256, audio SHA-256) of a regular MP3, or None if unreadable."""
    if path.is_symlink() or not path.is_file():
        return None
    try:
        sliced = ts_tag_slice.slice_mp3(path)
    except (OSError, TagSliceError):
        return None
    return sliced.file_sha256, sliced.audio_sha256


def _is_case_twin(renamed: Path, original: Path) -> bool:
    """Return True when both names reach one non-symlink file (a case-only rename)."""
    try:
        renamed_stat = os.lstat(renamed)
        original_stat = os.lstat(original)
    except OSError:
        return False
    if stat.S_ISLNK(renamed_stat.st_mode) or stat.S_ISLNK(original_stat.st_mode):
        return False
    return os.path.samestat(renamed_stat, original_stat)


def _audio_matches(path: Path, before: TrackBefore) -> bool:
    """Return True when *path* is a readable MP3 holding the backed-up audio."""
    digests = file_digests(path)
    return digests is not None and digests[1] == before.audio_sha256


class TrackLocator:
    """Locates each track of one album once, caching the answer by its recorded path."""

    def __init__(self, album: Path, entries: Sequence[ManifestTrack]) -> None:
        """Locate tracks of *album* recorded by the run whose *entries* are given.

        Every name an entry records (its `path` or `renamed_to`) is claimed, and a
        folder scan never takes a claimed file; an audio hash two entries share is
        never matched by a scan at all.
        """
        self._album = album
        self._found: dict[str, Location] = {}
        self._claimed = frozenset(
            _norm_key(name)
            for entry in entries
            for name in (entry.path, entry.renamed_to)
            if name is not None
        )
        self._entries = tuple(entries)
        self._renamed_onto = {
            _norm_key(entry.renamed_to): entry.path
            for entry in entries
            if entry.renamed_to is not None
        }

    @functools.cached_property
    def _audio_counts(self) -> Counter[str]:
        """Count the run's tracks by audio hash, clean ones included (first scan only).

        A backed-up entry counts by its recorded hash; a clean entry (no backup)
        records none, so its file is read where it sits.
        """
        hashes = []
        for entry in self._entries:
            if entry.before is not None:
                hashes.append(entry.before.audio_sha256)
            elif (digests := file_digests(self._album / entry.path)) is not None:
                hashes.append(digests[1])
        return Counter(hashes)

    def _taken_by_rename(self, entry: ManifestTrack) -> bool:
        """Return True when another entry was renamed onto *entry*'s original name."""
        owner = self._renamed_onto.get(_norm_key(entry.path))
        return owner is not None and owner != entry.path

    def rel_of(self, entry: ManifestTrack) -> str:
        """Return the album-relative path undo should check for *entry*."""
        return self.locate(entry).rel

    def locate(self, entry: ManifestTrack) -> Location:
        """Return where *entry*'s track is now (cached after the first call)."""
        if entry.path not in self._found:
            self._found[entry.path] = self._resolve(entry)
        return self._found[entry.path]

    def _resolve(self, entry: ManifestTrack) -> Location:
        """Apply the R21 order to one entry."""
        recorded = entry.renamed_to or entry.path
        if entry.undone or entry.before is None:
            return Location(recorded, LocationKind.RECORDED)
        before = entry.before
        original = self._album / entry.path
        digests = file_digests(original)
        if entry.renamed_to is not None:
            renamed = self._album / entry.renamed_to
            if _is_case_twin(renamed, original):
                return Location(entry.renamed_to, LocationKind.RENAMED)
            if digests is not None and digests[0] == before.file_sha256_before:
                leftover = entry.renamed_to if renamed.exists() else None
                return Location(entry.path, LocationKind.RESTORED, leftover)
            if _audio_matches(renamed, before):
                return Location(entry.renamed_to, LocationKind.RENAMED)
        if original.exists() and not self._taken_by_rename(entry):
            return Location(entry.path, LocationKind.IN_PLACE)
        if entry.after is not None:
            return Location(recorded, LocationKind.MISSING)
        return self._scan(entry, before, recorded)

    def _scan(
        self, entry: ManifestTrack, before: TrackBefore, recorded: str
    ) -> Location:
        """Search the track's folder for the one MP3 holding its backed-up audio."""
        folder = PurePosixPath(entry.path).parent
        directory = self._album / folder
        names = (
            sorted(p.name for p in directory.iterdir()) if directory.is_dir() else []
        )
        matches = [
            rel
            for name in names
            if name.casefold().endswith(_MP3_SUFFIX)
            and _norm_key(rel := (folder / name).as_posix()) not in self._claimed
            and _audio_matches(directory / name, before)
        ]
        if not matches:
            return Location(recorded, LocationKind.MISSING)
        unique = len(matches) == 1 and self._audio_counts[before.audio_sha256] == 1
        if unique:
            return Location(matches[0], LocationKind.FOUND)
        return Location(matches[0], LocationKind.AMBIGUOUS, candidates=tuple(matches))
