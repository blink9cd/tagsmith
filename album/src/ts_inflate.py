"""A capped inflate for mutagen's compressed ID3 frames, installed once for every reader.

mutagen 1.48.1 inflates a zlib-compressed ID3 frame (v2.3, or v2.4 with the compression
flag set) whole with `zlib.decompress` and no output bound, so a tiny tag can declare
frames inflating to hundreds of MiB. `install` replaces `zlib` in mutagen's ID3 frame
module with `BOUNDED_ZLIB` and wraps mutagen's `read_frames` in `tag_budget` so both
individual frames and cumulative inflation across one tag are capped by
`MAX_INFLATED_BYTES`.

Refusals raise `InflateOverCapError` (an `OSError` with `errno.EFBIG`), which mutagen's
loaders convert into `mutagen.id3.error` (a `MutagenError`) just like a truncated tag.
Non-zlib streams still raise `zlib.error` so mutagen's own malformed-frame fallbacks
continue to work unchanged.

Entry point assumptions: imported only, with ``src/`` on ``sys.path``; importing changes
nothing until `install` is called.
"""

from __future__ import annotations

import contextlib
import errno
import zlib
from collections.abc import Iterator
from contextvars import ContextVar
from typing import Any, Final

from mutagen.id3 import _frames as id3_frames
from mutagen.id3 import _tags as id3_tags

#: Chunk size counted and discarded before inflating for keeps; upper bound on refused memory.
INFLATE_CHUNK_BYTES: Final = 64 * 1024
#: Largest embedded cover picture expected in a real tag, with comfortable headroom.
MAX_PICTURE_BYTES: Final = 32 * 1024 * 1024
#: Slack for a picture frame's MIME type and description metadata.
PICTURE_FRAME_SLACK: Final = 64 * 1024
#: Maximum bytes one compressed ID3 frame or one tag's cumulative compressed frames may
#: inflate to. Read at each inflate so tests can lower it.
MAX_INFLATED_BYTES: Final = MAX_PICTURE_BYTES + PICTURE_FRAME_SLACK


class InflateOverCapError(OSError):
    """A compressed ID3 frame or tag inflated past `MAX_INFLATED_BYTES`."""


# fuzz-target
def count_inflated(data: bytes, limit: int) -> int:
    """Count how many bytes zlib stream *data* inflates to, stopping a chunk past *limit*.

    Output is counted `INFLATE_CHUNK_BYTES` at a time and dropped. Counting continues
    while input remains or while the last chunk was full (zlib may still buffer output).
    Non-zlib streams raise `zlib.error`.
    """
    inflater = zlib.decompressobj()
    step = inflater.decompress(data, INFLATE_CHUNK_BYTES)
    total = len(step)
    while total <= limit and (
        inflater.unconsumed_tail or len(step) == INFLATE_CHUNK_BYTES
    ):
        step = inflater.decompress(inflater.unconsumed_tail, INFLATE_CHUNK_BYTES)
        total += len(step)
    return total


def inflate_bounded(data: bytes, limit: int) -> bytes:
    """Inflate zlib stream *data*, raising `InflateOverCapError` if it exceeds *limit*.

    Counts first with `count_inflated` so an oversized stream is refused holding at most
    one chunk, then inflates with `zlib.decompress` so truncated or malformed streams
    still raise `zlib.error`.
    """
    if count_inflated(data, limit) > limit:
        raise InflateOverCapError(errno.EFBIG, "a compressed ID3 frame past the cap")
    return zlib.decompress(data)


#: Remaining compressed-frame inflate budget for the active tag load, or None outside one.
_TAG_REMAINING: ContextVar[list[int] | None] = ContextVar(
    "ts_inflate_tag_remaining", default=None
)
#: mutagen's original `read_frames`, captured once so repeated `install` calls never nest.
_REAL_READ_FRAMES: Final[Any] = id3_tags.read_frames


@contextlib.contextmanager
def tag_budget(limit: int | None = None) -> Iterator[None]:
    """Bound cumulative compressed-frame inflation across one tag load.

    Defaults to `MAX_INFLATED_BYTES`, read when the budget opens, so lowering that
    constant in a test lowers both per-frame and per-tag caps together.
    """
    cap = MAX_INFLATED_BYTES if limit is None else limit
    token = _TAG_REMAINING.set([cap])
    try:
        yield
    finally:
        _TAG_REMAINING.reset(token)


class BoundedZlib:
    """Drop-in `zlib` shim for mutagen's ID3 frame module with capped `decompress`."""

    def decompress(self, data: bytes) -> bytes:
        """Inflate *data* within `MAX_INFLATED_BYTES` and any active tag budget."""
        budget = _TAG_REMAINING.get()
        limit = (
            MAX_INFLATED_BYTES if budget is None else min(MAX_INFLATED_BYTES, budget[0])
        )
        inflated = inflate_bounded(data, limit)
        if budget is not None:
            budget[0] -= len(inflated)
        return inflated

    def __getattr__(self, name: str) -> Any:
        """Forward all other attributes (such as `zlib.error`) unchanged."""
        return getattr(zlib, name)


#: The shim `install` places on mutagen's ID3 frame module.
BOUNDED_ZLIB: Final = BoundedZlib()


def _bounded_read_frames(header: Any, data: bytes, known_frames: Any) -> Any:
    """Run mutagen's `read_frames` under a fresh per-tag inflate budget."""
    with tag_budget():
        return _REAL_READ_FRAMES(header, data, known_frames)


def install() -> None:
    """Install per-frame and per-tag inflate caps into mutagen; repeated calls are no-ops."""
    # setattr avoids mypy complaining about assigning shims to module/function attributes.
    setattr(id3_frames, "zlib", BOUNDED_ZLIB)
    setattr(id3_tags, "read_frames", _bounded_read_frames)
