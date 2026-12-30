"""Domain errors raised and handled across tagsmith modules.

Aliases `TagsmithError` to `ak_errors.AlbumKitError`, re-exports shared `album_kit`
errors, and defines tagsmith-specific errors (`TagSliceError`, `AudioChangedError`,
`AmbiguousTrackError`).
Pure: no I/O, no printing.
"""

from __future__ import annotations

import ts_located  # noqa: F401 - puts shared libraries on sys.path
from ak_errors import AlbumKitError
from ak_errors import AlbumUnusableError as AlbumUnusableError
from ak_errors import ConfigError as ConfigError
from ak_errors import ManifestSchemaError as ManifestSchemaError
from ak_errors import NoRunError as NoRunError
from ak_errors import ReadBackError as ReadBackError
from ak_errors import TrackNotInRunError as TrackNotInRunError
from ak_errors import UnreadableRunError as UnreadableRunError

#: Base class for tagsmith domain errors, aliased directly to album_kit's base error.
TagsmithError = AlbumKitError


class TagSliceError(TagsmithError):
    """A track's ID3 tag / audio-stream boundary could not be sliced safely."""


class AudioChangedError(TagsmithError):
    """Post-write audio-stream bytes differed from the pre-write audio stream."""


class AmbiguousTrackError(TagsmithError):
    """A `--track` name answers to more than one track of a run, so none is chosen."""


class PeerRunNewerError(TagsmithError):
    """An undo was refused because the other half holds a newer run on the same album."""
