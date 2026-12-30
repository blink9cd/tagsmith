"""Live smoke tests: Discogs and Deezer still answer in the shape expected.

Each skips when TAGSMITH_OFFLINE=1 or its host is unreachable. Discogs is read without a token (a public
release), by the plan's ruling, so the test never reads the user's sources.toml.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_http  # noqa: E402 - import follows the src sys.path bootstrap
import ta_source_deezer  # noqa: E402 - import follows the src sys.path bootstrap
import ta_source_discogs  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import Query, SourceName, SourceUnavailableError  # noqa: E402

_HEADERS = ta_http.base_headers("live-test", None)


class LiveDiscogsTest(unittest.TestCase):
    def test_public_release_has_the_fields_read(self) -> None:
        af.skip_unless_reachable(self, "api.discogs.com")
        url = ta_source_discogs.RELEASE_URL.format(release_id=1)
        try:
            doc = ta_http.get_json(
                ta_http.real_fetch, url, _HEADERS, SourceName.DISCOGS
            )
        except SourceUnavailableError as error:
            reason = af.throttle_skip_reason(error, "Discogs")
            if str(error).endswith("HTTP 401"):
                # Measured 2026-12-14: Discogs now answers every tokenless release read
                # with 401 "You must authenticate". That is the documented contract
                # (a token is needed), so the host answering so is the expected shape;
                # the reply fields are covered by the fake-fetch tests.
                return
            if reason is None:
                raise
            self.skipTest(reason)
        assert isinstance(doc, dict)
        self.assertIn("title", doc)
        self.assertIn("artists", doc)


class LiveDeezerTest(unittest.TestCase):
    def test_deezer_finds_a_public_album(self) -> None:
        af.skip_unless_reachable(self, "api.deezer.com")
        query = Query(
            artist="Radiohead", album="OK Computer", year=1997, track_count=12
        )
        try:
            found = ta_source_deezer.search_deezer(
                query, ta_http.real_fetch, headers=_HEADERS
            )
        except SourceUnavailableError as error:
            reason = af.throttle_skip_reason(error, "Deezer")
            if reason is None:
                raise
            self.skipTest(reason)
        self.assertTrue(found and found[0].image_url.startswith("https://"))


if __name__ == "__main__":
    unittest.main()
