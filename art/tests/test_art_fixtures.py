"""Tests for the art fixtures themselves: images, MP3 pictures, and the fake fetch."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE), str(_HERE.parent / "src")]

import art_fixtures  # noqa: E402 - import follows the sys.path bootstrap
from mutagen.id3 import ID3  # noqa: E402 - mutagen is a project dependency
from PIL import Image  # noqa: E402 - Pillow is a project dependency


class ImageFixturesTest(unittest.TestCase):
    def test_jpeg_carries_the_chosen_blocks(self) -> None:
        plain = Image.open(io.BytesIO(art_fixtures.jpeg_bytes(40, 30)))
        self.assertEqual(plain.size, (40, 30))
        rich = art_fixtures.jpeg_bytes(
            40, 30, exif=True, comment=b"hi", xmp=True, icc=True
        )
        self.assertIn(b"Exif", rich)
        self.assertIn(b"hi", rich)
        self.assertIn(b"xmpmeta", rich)
        self.assertIn(b"ICC_PROFILE", rich)

    def test_noise_jpeg_is_large_and_seeded(self) -> None:
        first = art_fixtures.noise_jpeg_bytes(40, 40)
        self.assertEqual(first, art_fixtures.noise_jpeg_bytes(40, 40))
        self.assertNotEqual(first, art_fixtures.noise_jpeg_bytes(40, 40, seed=1))
        self.assertGreater(len(first), len(art_fixtures.jpeg_bytes(40, 40)))

    def test_png_text_and_icc(self) -> None:
        plain = art_fixtures.png_bytes(16, 16)
        rich = art_fixtures.png_bytes(16, 16, text="note", icc=True)
        self.assertNotIn(b"tEXt", plain)
        self.assertIn(b"tEXt", rich)
        self.assertIn(b"iCCP", rich)


class Mp3FixtureTest(unittest.TestCase):
    def test_pictures_and_frames_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = art_fixtures.write_mp3_with_pictures(
                Path(tmp) / "sub" / "a.mp3",
                [(3, "image/jpeg", b"jpg", "front"), (4, "image/png", b"png", "")],
                frames={"TALB": "Album"},
            )
            tags = ID3(path)
            self.assertEqual(len(tags.getall("APIC")), 2)
            self.assertEqual(str(tags["TALB"]), "Album")


class FakeFetchTest(unittest.TestCase):
    def test_longest_prefix_wins_and_calls_are_recorded(self) -> None:
        fake = art_fixtures.FakeFetch(
            {
                "https://a.example/": b"short",
                "https://a.example/x": b"long",
                "https://b.example/": OSError("down"),
            }
        )
        self.assertEqual(
            fake("https://a.example/xy", timeout=1.0, limit=9, headers={"h": "v"}),
            b"long",
        )
        self.assertEqual(fake.calls, [("https://a.example/xy", {"h": "v"}, 9)])
        with self.assertRaises(OSError):
            fake("https://b.example/", timeout=1.0, limit=9, headers={})
        with self.assertRaises(OSError):
            fake("https://c.example/", timeout=1.0, limit=9, headers={})


class SkipUnlessReachableTest(unittest.TestCase):
    def test_reachable_host_does_not_skip(self) -> None:
        with (
            mock.patch.dict(os.environ, {"TAGSMITH_OFFLINE": ""}),
            mock.patch("socket.create_connection") as connect,
        ):
            art_fixtures.skip_unless_reachable(self, "host.example")
        connect.assert_called_once()

    def test_unreachable_host_skips(self) -> None:
        with (
            mock.patch.dict(os.environ, {"TAGSMITH_OFFLINE": ""}),
            mock.patch("socket.create_connection", side_effect=OSError),
        ):
            with self.assertRaises(unittest.SkipTest):
                art_fixtures.skip_unless_reachable(self, "host.example")

    def test_offline_env_skips_without_connecting(self) -> None:
        with (
            mock.patch.dict(os.environ, {"TAGSMITH_OFFLINE": "1"}),
            mock.patch("socket.create_connection") as connect,
        ):
            with self.assertRaises(unittest.SkipTest):
                art_fixtures.skip_unless_reachable(self, "host.example")
        connect.assert_not_called()

    def test_offline_env_zero_does_not_skip(self) -> None:
        with (
            mock.patch.dict(os.environ, {"TAGSMITH_OFFLINE": "0"}),
            mock.patch("socket.create_connection") as connect,
        ):
            art_fixtures.skip_unless_reachable(self, "host.example")
        connect.assert_called_once()


if __name__ == "__main__":  # pragma: no cover - direct execution convenience
    unittest.main()
