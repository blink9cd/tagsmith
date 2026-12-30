"""Tests for downloading and measuring candidate images at the fake fetch seam."""

from __future__ import annotations

import email.message
import http.client
import io
import sys
import unittest
import urllib.error
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_download  # noqa: E402 - import follows the src sys.path bootstrap
from ta_types import (  # noqa: E402 - import follows the src sys.path bootstrap
    IMAGE_LIMIT_BYTES,
    Candidate,
    ImageRefusedError,
    MatchKind,
    SourceName,
    SourceUnavailableError,
)


def _cand(url: str) -> Candidate:
    return Candidate(SourceName.CAA, "Band", "Record", url)


class DownloadTest(unittest.TestCase):
    def test_an_image_is_fetched_with_the_image_limit_and_measured(self) -> None:
        url = "https://img.example/a.jpg"
        fetch = af.FakeFetch({url: af.jpeg_bytes(30, 20)})
        data, info = ta_download.download_image(fetch, url, {"User-Agent": "t"})
        self.assertEqual((info.width, info.height), (30, 20))
        self.assertEqual(fetch.calls[0][2], IMAGE_LIMIT_BYTES)
        self.assertEqual(data[:2], b"\xff\xd8")

    def test_plain_http_is_refused_unfetched(self) -> None:
        fetch = af.FakeFetch({})
        with self.assertRaises(ImageRefusedError):
            ta_download.download_image(fetch, "http://img.example/a.jpg", {})
        self.assertEqual(fetch.calls, [])

    def test_host_failure_and_bad_image(self) -> None:
        with self.assertRaises(SourceUnavailableError):
            ta_download.download_image(af.FakeFetch({}), "https://img.example/x", {})
        bad = af.FakeFetch({"https://img.example/": b"<html>"})
        with self.assertRaises(ImageRefusedError):
            ta_download.download_image(bad, "https://img.example/x", {})

    def test_an_http_error_is_the_host_failing(self) -> None:
        error = urllib.error.HTTPError(
            "https://img.example/x",
            503,
            "busy",
            email.message.Message(),
            io.BytesIO(b""),
        )
        fetch = af.FakeFetch({"https://img.example/": error})
        with self.assertRaises(SourceUnavailableError) as raised:
            ta_download.download_image(fetch, "https://img.example/x", {})
        self.assertIn("503", str(raised.exception))

    def test_an_over_limit_body_is_a_refused_image(self) -> None:
        fetch = af.FakeFetch({"https://img.example/": ValueError("body too big")})
        with self.assertRaises(ImageRefusedError):
            ta_download.download_image(fetch, "https://img.example/x", {})

    def test_a_protocol_failure_is_the_host_failing(self) -> None:
        fetch = af.FakeFetch({"https://img.example/": http.client.IncompleteRead(b"")})
        with self.assertRaises(SourceUnavailableError):
            ta_download.download_image(fetch, "https://img.example/x", {})

    def test_measure_keeps_what_measures_and_notes_the_rest(self) -> None:
        fetch = af.FakeFetch({"https://ok.example/": af.png_bytes(9, 9)})
        measured, notes = ta_download.measure(
            fetch,
            [
                (_cand("https://ok.example/a.png"), MatchKind.EXACT),
                (_cand("https://down.example/b"), MatchKind.EDITION),
            ],
            lambda url: {"X-Url": url},
        )
        self.assertEqual([m.info.width for m in measured], [9])
        self.assertEqual(len(notes), 1)
        self.assertIn("the Cover Art Archive", notes[0])
        self.assertEqual(
            [c[1]["X-Url"] for c in fetch.calls], [c[0] for c in fetch.calls]
        )


if __name__ == "__main__":
    unittest.main()
