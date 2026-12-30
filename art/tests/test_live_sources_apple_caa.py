"""Live smoke tests: Apple and the Cover Art Archive still answer in the shape expected.

Each skips when TAGSMITH_OFFLINE=1 or its host is unreachable. They send one public album's names.
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_http  # noqa: E402 - import follows the src sys.path bootstrap
import ta_source_apple  # noqa: E402 - import follows the src sys.path bootstrap
import ta_source_caa  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import Candidate, Query, SourceUnavailableError  # noqa: E402 - src path bootstrap

_PUBLIC_ALBUM = Query(
    artist="Radiohead", album="OK Computer", year=1997, track_count=12
)
_HEADERS = ta_http.base_headers("live-test", None)
#: Seconds waited before each retry: MusicBrainz answers 503 to a client past its rate.
_RETRY_WAITS_S = (2.0, 5.0)


def _search_caa_with_retries() -> tuple[Candidate, ...]:
    """Ask MusicBrainz, retrying after an escalating wait when it refuses for pacing."""
    for wait in _RETRY_WAITS_S:
        try:
            return ta_source_caa.search_caa(
                _PUBLIC_ALBUM, ta_http.real_fetch, headers=_HEADERS
            )
        except SourceUnavailableError:
            time.sleep(wait)
    return ta_source_caa.search_caa(_PUBLIC_ALBUM, ta_http.real_fetch, headers=_HEADERS)


class ThrottleDecisionTest(unittest.TestCase):
    """Which final failures skip the live test and which fail it (no network)."""

    def test_only_a_503_or_429_reply_is_a_throttle(self) -> None:
        for code in (503, 429):
            error = SourceUnavailableError(f"the Cover Art Archive: HTTP {code}")
            self.assertEqual(
                af.throttle_skip_reason(error, "MusicBrainz"),
                f"MusicBrainz throttled the request (HTTP {code})",
            )
        others = (
            "the Cover Art Archive: HTTP 500",
            "the Cover Art Archive: HTTP 404",
            "the Cover Art Archive: the reply is not JSON",
            "the Cover Art Archive: TimeoutError",
        )
        for text in others:
            with self.subTest(text=text):
                self.assertIsNone(
                    af.throttle_skip_reason(SourceUnavailableError(text), "MusicBrainz")
                )


class LiveAppleTest(unittest.TestCase):
    def test_apple_finds_a_public_album(self) -> None:
        af.skip_unless_reachable(self, "itunes.apple.com")
        found = ta_source_apple.search_apple(
            _PUBLIC_ALBUM, ta_http.real_fetch, headers=_HEADERS, max_px=3000
        )
        self.assertTrue(found and found[0].image_url.startswith("https://"))


class LiveCoverArtArchiveTest(unittest.TestCase):
    def test_musicbrainz_search_answers_with_releases(self) -> None:
        af.skip_unless_reachable(self, "musicbrainz.org")
        try:
            found = _search_caa_with_retries()
        except SourceUnavailableError as error:
            reason = af.throttle_skip_reason(error, "MusicBrainz")
            if reason is None:
                raise
            self.skipTest(reason)
        self.assertTrue(any(c.album.casefold() == "ok computer" for c in found))


if __name__ == "__main__":
    unittest.main()
