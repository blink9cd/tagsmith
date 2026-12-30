"""Tagsmith's `ToolLayout` and MP3 filename predicate for `album_kit` delegation.

Defines `MP3_SUFFIX`, `is_mp3_name`, and `TAGSMITH_LAYOUT` once so every album and
sweep module shares the exact same run folder (``.tagsmith``), lock filename, and
track-matching rule.
"""

from __future__ import annotations

from typing import Final

import ts_located  # noqa: F401 - puts shared libraries on sys.path
from ak_layout import ToolLayout

#: Canonical lowercase MP3 filename suffix matched case-insensitively.
MP3_SUFFIX: Final = ".mp3"
#: Hidden folder under an album holding the lock file and per-run backups.
RUN_FOLDER_NAME: Final = ".tagsmith"
#: Lock filename inside the per-album run folder.
LOCK_NAME: Final = "lock"
#: Hidden folder under an album holding the art half's per-run backups. Its name is the
#: documented contract between the two halves: the art layout and this one must agree.
ART_RUN_FOLDER_NAME: Final = ".tagsmith-art"
#: Hidden folder under an album holding the identify half's per-run backups.
IDENTIFY_RUN_FOLDER_NAME: Final = ".tagsmith-identify"
#: The folder inside the tag half's run folder holding every `tagsmith fix` record, one
#: run-id folder each. Fix writes them; the tag half's accept and prune remove them. It
#: is no `ToolLayout.ignored_entries` item: track discovery skips those names anywhere in
#: an album, and an album may hold a visible folder named ``fix``.
FIX_FOLDER_NAME: Final = "fix"
#: The record's file name inside its folder.
FIX_RECORD_NAME: Final = "record.json"
#: The lock a fix holds beside its record until it ends. It takes the album lock only
#: step by step, so this alone says that a fix is still running.
FIX_LOCK_NAME: Final = "running.lock"


def is_mp3_name(name: str) -> bool:
    """Return whether *name* ends with `MP3_SUFFIX` (case-insensitive)."""
    return name.lower().endswith(MP3_SUFFIX)


#: Shared `ToolLayout` passed to `album_kit` run, lock, discovery, and undo helpers.
#: The art and identify halves share its lock, so accept keeps the lock while their
#: runs exist.
TAGSMITH_LAYOUT: Final = ToolLayout(
    tool_name="tagsmith",
    run_folder_name=RUN_FOLDER_NAME,
    is_track_name=is_mp3_name,
    lock_name=LOCK_NAME,
    lock_sharers=frozenset({ART_RUN_FOLDER_NAME, IDENTIFY_RUN_FOLDER_NAME}),
)

#: The art half's layout as the tag half reads it: only its run folder is listed, to
#: find runs a tag undo would revert. It shares the tag half's lock folder.
ART_PEER_LAYOUT: Final = ToolLayout(
    tool_name="tagsmith-art",
    run_folder_name=ART_RUN_FOLDER_NAME,
    is_track_name=is_mp3_name,
    lock_name=LOCK_NAME,
    lock_folder_name=RUN_FOLDER_NAME,
)

#: The identify half's layout as the tag half reads it: only its run folder is listed,
#: to find runs an undo would revert. It shares the tag half's lock folder.
IDENTIFY_PEER_LAYOUT: Final = ToolLayout(
    tool_name="tagsmith-identify",
    run_folder_name=IDENTIFY_RUN_FOLDER_NAME,
    is_track_name=is_mp3_name,
    lock_name=LOCK_NAME,
    lock_folder_name=RUN_FOLDER_NAME,
)
