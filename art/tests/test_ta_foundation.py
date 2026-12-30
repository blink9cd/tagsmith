"""Tests for the art half's shared types, layout, `[art]` rules, and pacing."""

from __future__ import annotations

import importlib
import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import ta_layout  # noqa: E402 - import follows the src sys.path bootstrap
import ta_pace  # noqa: E402 - import follows the src sys.path bootstrap
import ta_rules  # noqa: E402 - import follows the src sys.path bootstrap
import ta_types as tt  # noqa: E402 - import follows the src sys.path bootstrap
import ts_layout  # noqa: E402 - on sys.path through ta_located
from ts_errors import ConfigError, TagsmithError  # noqa: E402 - on sys.path through ta_located
from ts_layout import TAGSMITH_LAYOUT  # noqa: E402 - on sys.path through ta_located


class LocatedTest(unittest.TestCase):
    def test_reimport_keeps_the_album_source_on_the_path(self) -> None:
        import ta_located  # noqa: PLC0415 - the module under test

        importlib.reload(ta_located)
        # Other test modules put folders on the path too, so a count would depend on
        # which ran first; the module's promise is that the folder is there.
        album_src = str(_HERE.parents[1] / "album" / "src")
        self.assertIn(album_src, sys.path)


class LayoutTest(unittest.TestCase):
    def test_art_shares_the_tag_halfs_lock_file(self) -> None:
        self.assertEqual(ta_layout.ART_LAYOUT.run_folder_name, ".tagsmith-art")
        self.assertTrue(ta_layout.ART_LAYOUT.shares_lock)
        self.assertEqual(ta_layout.ART_LAYOUT.lock_folder, TAGSMITH_LAYOUT.lock_folder)
        self.assertEqual(ta_layout.ART_LAYOUT.lock_name, TAGSMITH_LAYOUT.lock_name)
        self.assertIn(".proposal", ta_layout.ART_LAYOUT.ignored_entries)

    def test_art_layout_agrees_with_the_tag_halfs_peer_view(self) -> None:
        mine, peer = ta_layout.ART_LAYOUT, ts_layout.ART_PEER_LAYOUT
        self.assertIs(ta_layout.ART_RUN_FOLDER, ts_layout.ART_RUN_FOLDER_NAME)
        self.assertEqual(mine.run_folder_name, peer.run_folder_name)
        self.assertEqual(mine.lock_name, peer.lock_name)
        self.assertEqual(mine.lock_folder, peer.lock_folder)
        self.assertEqual(mine.tool_name, peer.tool_name)

    def test_proposal_dir_sits_in_the_art_run_folder(self) -> None:
        album = Path("album")
        self.assertEqual(
            ta_layout.proposal_dir(album), album / ".tagsmith-art" / ".proposal"
        )


class TypesTest(unittest.TestCase):
    def test_secret_never_shows_its_value(self) -> None:
        secret = tt.Secret("abc")
        self.assertEqual(secret.reveal(), "abc")
        self.assertNotIn("abc", repr(secret))
        self.assertNotIn("abc", str(secret))
        self.assertNotIn("abc", f"{secret}")

    def test_picture_digest_and_front_cover(self) -> None:
        picture = tt.Picture(
            picture_type=3, mime="image/jpeg", description="", data=b"x"
        )
        self.assertEqual(len(picture.sha256), 64)
        self.assertTrue(picture.is_front_cover)
        self.assertFalse(tt.Picture(4, "image/jpeg", "", b"x").is_front_cover)

    def test_source_order_is_d4(self) -> None:
        self.assertEqual(
            tt.SOURCE_ORDER,
            (
                tt.SourceName.APPLE,
                tt.SourceName.CAA,
                tt.SourceName.DISCOGS,
                tt.SourceName.DEEZER,
            ),
        )
        self.assertEqual(set(tt.SOURCE_LABELS), set(tt.SOURCE_ORDER))

    def test_caps_follow_section_7(self) -> None:
        self.assertEqual(tt.IMAGE_LIMIT_BYTES, 32 * 1024 * 1024)
        self.assertEqual(tt.MAX_DECODE_PIXELS, 64_000_000)

    def test_secret_compares_and_hashes_by_value(self) -> None:
        self.assertEqual(tt.Secret("a"), tt.Secret("a"))
        self.assertNotEqual(tt.Secret("a"), tt.Secret("b"))
        self.assertNotEqual(tt.Secret("a"), "a")
        self.assertEqual(hash(tt.Secret("a")), hash(tt.Secret("a")))

    def test_errors_descend_from_the_tag_halfs_base(self) -> None:
        self.assertTrue(issubclass(tt.ProposalError, tt.ArtError))
        self.assertTrue(issubclass(tt.ArtError, TagsmithError))

    def test_image_info_square_and_short_side(self) -> None:
        info = tt.ImageInfo(tt.ImageFormat.JPEG, 1000, 994, 10, False, False)
        self.assertFalse(info.is_square)
        self.assertEqual(info.short_side, 994)
        self.assertEqual(info.pixels, 994_000)
        self.assertEqual(info.long_side, 1000)
        self.assertTrue(
            tt.ImageInfo(tt.ImageFormat.PNG, 5, 5, 1, False, False).is_square
        )


class ArtRulesTest(unittest.TestCase):
    def test_defaults_match_the_spec(self) -> None:
        rules = ta_rules.ArtRules()
        self.assertEqual(
            rules.fix,
            frozenset(
                {
                    ta_rules.FixCategory.STRIP_METADATA,
                    ta_rules.FixCategory.WRITE_SIDECAR,
                }
            ),
        )
        self.assertEqual(
            (rules.min_px, rules.max_px, rules.max_bytes), (1000, 3000, 2_000_000)
        )
        self.assertEqual(rules.ask_ratio, 0.01)
        self.assertEqual(rules.sidecar_name, "folder")

    def test_missing_section_is_defaults(self) -> None:
        self.assertEqual(ta_rules.parse_art_section(None), ta_rules.ArtRules())

    def test_parses_every_key(self) -> None:
        rules = ta_rules.parse_art_section(
            {
                "fix": ["strip_metadata", "remove_extra_images"],
                "min_px": 1200,
                "ask_ratio": 0.02,
                "max_px": 4000,
                "max_bytes": 3_000_000,
                "sidecar_name": "cover",
            }
        )
        self.assertIn(ta_rules.FixCategory.REMOVE_EXTRA_IMAGES, rules.fix)
        self.assertEqual(rules.sidecar_name, "cover")
        self.assertNotEqual(rules.digest, ta_rules.ArtRules().digest)

    def test_refusals(self) -> None:
        bad: list[object] = [
            [],
            {"unknown": 1},
            {"fix": "strip_metadata"},
            {"fix": ["shrink"]},
            {"min_px": 0},
            {"min_px": True},
            {"max_px": 900},
            {"max_px": 0},
            {"ask_ratio": 1.0},
            {"ask_ratio": -0.1},
            {"ask_ratio": "x"},
            {"max_bytes": 0},
            {"sidecar_name": "a/b"},
            {"sidecar_name": "folder.jpg"},
            {"sidecar_name": 3},
        ]
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(ConfigError):
                ta_rules.parse_art_section(raw)

    def test_load_reads_the_art_table_of_rules_toml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "tagsmith" / "rules.toml"
            target.parent.mkdir()
            target.write_text(
                "schema = 1\n[art]\nmin_px = 1400\n", encoding="utf-8", newline="\n"
            )
            env = {"HOME": tmp, "XDG_CONFIG_HOME": tmp}
            self.assertEqual(ta_rules.load_art_rules(None, env).min_px, 1400)
            empty = {"HOME": tmp, "XDG_CONFIG_HOME": str(Path(tmp) / "none")}
            self.assertEqual(ta_rules.load_art_rules(None, empty), ta_rules.ArtRules())
            with self.assertRaises(ConfigError):
                ta_rules.load_art_rules(Path(tmp) / "absent.toml", env)
            target.write_text("schema = 1\n[art\n", encoding="utf-8", newline="\n")
            with self.assertRaises(ConfigError):
                ta_rules.load_art_rules(target, {"HOME": tmp, "XDG_CONFIG_HOME": tmp})


class PacerTest(unittest.TestCase):
    def test_waits_out_the_interval_per_host_only(self) -> None:
        now = [100.0]
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            now[0] += seconds

        pacer = ta_pace.Pacer(
            {"musicbrainz.org": 1.0}, clock=lambda: now[0], sleep=sleep
        )
        pacer.wait("https://musicbrainz.org/ws/2/release/?query=x")
        now[0] += 0.25
        pacer.wait("https://musicbrainz.org/ws/2/release/?query=y")
        pacer.wait("https://unpaced.example/a.jpg")
        pacer.wait("https://unpaced.example/b.jpg")
        self.assertEqual(slept, [0.75])

    def test_paced_fetch_waits_before_each_call(self) -> None:
        calls: list[str] = []

        class _Pacer(ta_pace.Pacer):
            def wait(self, url: str) -> None:
                calls.append(f"wait {url}")

        def fetch(url: str, *, timeout: float, limit: int, headers: object) -> bytes:
            calls.append(f"get {url}")
            return b"ok"

        wrapped = ta_pace.paced(fetch, _Pacer({}))
        self.assertEqual(
            wrapped("https://a.example/", timeout=1.0, limit=5, headers={}), b"ok"
        )
        self.assertEqual(calls, ["wait https://a.example/", "get https://a.example/"])

    def test_host_intervals_follow_the_ruling(self) -> None:
        self.assertEqual(ta_pace.HOST_INTERVALS["musicbrainz.org"], 1.0)
        self.assertEqual(ta_pace.HOST_INTERVALS["itunes.apple.com"], 3.0)


if __name__ == "__main__":  # pragma: no cover - direct execution convenience
    unittest.main()
