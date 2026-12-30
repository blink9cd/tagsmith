"""Per-host pacing, so a sweep keeps each source's rate limit across every album.

One `Pacer` lives for a whole run. Before each request it sleeps out what remains of
the host's interval since that host's last request; hosts not listed are not paced.
"""

from __future__ import annotations

import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Final

import ta_located  # noqa: F401 - puts the album tool and shared libraries on sys.path
from ta_types import Fetch

#: Seconds between requests to each host (the plan's pacing ruling). MusicBrainz states
#: one request a second; the others are kept well inside their published limits.
HOST_INTERVALS: Final[Mapping[str, float]] = MappingProxyType(
    {
        "itunes.apple.com": 3.0,
        "musicbrainz.org": 1.0,
        "coverartarchive.org": 1.0,
        "api.discogs.com": 1.0,
        "api.deezer.com": 0.2,
    }
)


@dataclass
class Pacer:
    """Sleep out each host's interval before its next request."""

    intervals: Mapping[str, float]
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    _last: dict[str, float] = field(default_factory=dict, init=False, repr=False)

    def wait(self, url: str) -> None:
        """Wait until *url*'s host may be asked again, then mark it asked."""
        host = urllib.parse.urlsplit(url).hostname or ""
        interval = self.intervals.get(host, 0.0)
        last = self._last.get(host)
        if last is not None:
            remaining = interval - (self.clock() - last)
            if remaining > 0:
                self.sleep(remaining)
        self._last[host] = self.clock()


def paced(fetch: Fetch, pacer: Pacer) -> Fetch:
    """Return *fetch* with `pacer.wait` before every call."""

    def call(
        url: str, *, timeout: float, limit: int, headers: Mapping[str, str]
    ) -> bytes:
        pacer.wait(url)
        return fetch(url, timeout=timeout, limit=limit, headers=headers)

    return call
