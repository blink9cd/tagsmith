"""Tests for the fetch seam's headers and refusals, and for `sources.toml`."""

from __future__ import annotations

import os
import stat
import sys
import tempfile
import http.client
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src"), str(_HERE)]

import art_fixtures as af  # noqa: E402 - import follows the sys.path bootstrap
import ta_http  # noqa: E402 - import follows the src sys.path bootstrap
import ta_sources_config as tsc  # noqa: E402 - import follows the src sys.path bootstrap
import ta_types  # noqa: E402 - import follows the src sys.path bootstrap
import bounded_fetch  # noqa: E402 - on sys.path once ta_types has imported ta_located
from ta_types import Secret, SourceName, SourceUnavailableError  # noqa: E402
from ts_errors import ConfigError  # noqa: E402 - on sys.path through ta_located


def _symlink_or_skip(
    case: unittest.TestCase,
    link: Path,
    target: Path | str,
    *,
    target_is_directory: bool = False,
) -> None:
    """Create a symlink or skip the test on unprivileged Windows (WinError 1314)."""
    try:
        link.symlink_to(target, target_is_directory=target_is_directory)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            case.skipTest("symlinks require privilege on Windows")
        raise


class HttpTest(unittest.TestCase):
    def test_json_limit_is_bounded_fetchs_own(self) -> None:
        self.assertEqual(ta_types.JSON_LIMIT_BYTES, bounded_fetch.BODY_LIMIT_BYTES)

    def test_user_agent_is_generic_unless_a_contact_is_set(self) -> None:
        self.assertEqual(ta_http.user_agent("0.1.0", None), "tagsmith/0.1.0")
        self.assertEqual(
            ta_http.user_agent("0.1.0", "<contact>"), "tagsmith/0.1.0 ( <contact> )"
        )
        self.assertEqual(
            ta_http.base_headers("0.1.0", None)["User-Agent"], "tagsmith/0.1.0"
        )

    def test_headers_for_add_the_contact_only_for_the_hosts_that_ask_for_one(
        self,
    ) -> None:
        def agent(url: str) -> str:
            return ta_http.headers_for(url, "0.1.0", "<contact>")["User-Agent"]

        for url in (
            "https://musicbrainz.org/ws/2/release/?query=x",
            "https://coverartarchive.org/release/x/front",
            "https://MusicBrainz.org/ws/2/",
        ):
            self.assertIn("<contact>", agent(url), url)
        for url in (
            "https://itunes.apple.com/search",
            "https://is1-ssl.mzstatic.com/image.jpg",
            "https://api.deezer.com/search",
            "https://musicbrainz.org.example/",
            "not a url",
        ):
            self.assertEqual(agent(url), "tagsmith/0.1.0", url)
        bare = ta_http.headers_for("https://musicbrainz.org/", "0.1.0", None)
        self.assertEqual(bare["User-Agent"], "tagsmith/0.1.0")

    def test_real_fetch_refuses_plain_http_before_connecting(self) -> None:
        with self.assertRaises(ValueError):
            ta_http.real_fetch(
                "http://example.invalid/", timeout=1.0, limit=10, headers={}
            )

    def test_real_fetch_reads_a_bounded_body_through_the_opener(self) -> None:
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read1.side_effect = [b"abc", b""]
        opener = mock.Mock()
        opener.open.return_value = response
        with mock.patch.object(bounded_fetch, "build_opener", return_value=opener):
            body = ta_http.real_fetch(
                "https://api.example/x", timeout=2.0, limit=10, headers={"A": "b"}
            )
        self.assertEqual(body, b"abc")
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 2.0)

    def test_get_json_parses_and_reports_failures_without_headers(self) -> None:
        url = "https://api.example/x"
        ok = af.FakeFetch({url: b'{"a": 1}'})
        self.assertEqual(ta_http.get_json(ok, url, {}, SourceName.DEEZER), {"a": 1})
        http_error = urllib.error.HTTPError(url, 503, "busy", {}, None)  # type: ignore[arg-type]
        cases = {
            "HTTP 503": af.FakeFetch({url: http_error}),
            "TimeoutError": af.FakeFetch({url: TimeoutError("slow")}),
            "ValueError": af.FakeFetch({url: ValueError("Discogs token=x")}),
            "not JSON": af.FakeFetch({url: b"<html>"}),
            "not JSON ": af.FakeFetch({url: b"\xff\xfe"}),
        }
        for words, fetch in cases.items():
            with self.subTest(words=words):
                with self.assertRaises(SourceUnavailableError) as caught:
                    ta_http.get_json(
                        fetch,
                        url,
                        {"Authorization": "Discogs token=x"},
                        SourceName.DISCOGS,
                    )
                self.assertIn(words.strip(), str(caught.exception))
                self.assertNotIn("token=x", str(caught.exception))


class HostileReplyTest(unittest.TestCase):
    """A reply built to break the parser is a failed source, never an escaped error."""

    def test_huge_integers_deep_nesting_and_cut_bodies_are_failed_sources(self) -> None:
        url = "https://api.example/x"
        cases = {
            "digits": b"1" + b"0" * 5000,
            "nesting": b"[" * 200000 + b"]" * 200000,
        }
        for name, body in cases.items():
            with self.subTest(name=name), self.assertRaises(SourceUnavailableError):
                ta_http.get_json(af.FakeFetch({url: body}), url, {}, SourceName.APPLE)
        cut = af.FakeFetch({url: http.client.IncompleteRead(b"ab", 10)})
        with self.assertRaises(SourceUnavailableError) as caught:
            ta_http.get_json(cut, url, {}, SourceName.APPLE)
        self.assertIn("IncompleteRead", str(caught.exception))


class SourcesConfigTest(unittest.TestCase):
    def test_defaults_turn_on_every_source_but_tokenless_discogs(self) -> None:
        config = tsc.parse_sources("")
        self.assertTrue(config.is_on(SourceName.APPLE))
        self.assertFalse(config.is_on(SourceName.DISCOGS))
        self.assertIsNone(config.contact)

    def test_token_switches_and_contact(self) -> None:
        config = tsc.parse_sources(
            'contact = "<contact>"\n[discogs]\ntoken = "<discogs-token>"\n'
            "[deezer]\nenabled = false\n"
        )
        self.assertTrue(config.is_on(SourceName.DISCOGS))
        self.assertFalse(config.is_on(SourceName.DEEZER))
        self.assertEqual(config.discogs_token, Secret("<discogs-token>"))
        self.assertEqual(config.contact, "<contact>")
        self.assertNotIn("discogs-token", repr(config))

    def test_acoustid_api_key_is_accepted_and_kept_secret(self) -> None:
        config = tsc.parse_sources('acoustid_api_key = "demo-key"\n')
        self.assertEqual(config.acoustid_api_key, Secret("demo-key"))
        self.assertNotIn("demo-key", repr(config))
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sources.toml"
            target.write_text(
                'acoustid_api_key = "demo-key"\n', encoding="utf-8", newline="\n"
            )
            os.chmod(target, 0o600)
            loaded = tsc.load_sources(target, {})
            self.assertEqual(loaded.acoustid_api_key, Secret("demo-key"))
            self.assertNotIn("demo-key", repr(loaded))

    def test_invalid_acoustid_api_key_refused_without_quoting(self) -> None:
        for text in ('acoustid_api_key = ""\n', "acoustid_api_key = 42\n"):
            with self.subTest(text=text), self.assertRaises(ConfigError) as caught:
                tsc.parse_sources(text)
            self.assertIn("acoustid_api_key", str(caught.exception))

    def test_discogs_can_be_switched_off_even_with_a_token(self) -> None:
        config = tsc.parse_sources('[discogs]\nenabled = false\ntoken = "<t>"\n')
        self.assertFalse(config.is_on(SourceName.DISCOGS))

    def test_a_config_is_hashable_and_compares_by_value(self) -> None:
        one = tsc.parse_sources('[discogs]\ntoken = "<t>"\n')
        two = tsc.parse_sources('[discogs]\ntoken = "<t>"\n')
        self.assertEqual(one.discogs_token, two.discogs_token)
        self.assertEqual(hash(one.discogs_token), hash(two.discogs_token))

    def test_refusals_never_quote_the_token(self) -> None:
        bad = [
            "[discogs\n",
            "unknown = 1\n",
            "contact = 3\n",
            "apple = 1\n",
            "[apple]\nenabled = 1\n",
            "[apple]\nother = true\n",
            '[discogs]\ntoken = ""\n',
            "[deezer]\ntoken = 1\n",
            '[discogs]\nenabled = "<discogs-token>"\n',
            "[discogs]\ntoken = 5\n",
        ]
        for text in bad:
            with self.subTest(text=text), self.assertRaises(ConfigError) as caught:
                tsc.parse_sources(text)
            self.assertNotIn("discogs-token", str(caught.exception))

    @unittest.skipUnless(os.name == "posix", "the owner-only check is POSIX-only")
    def test_load_refuses_a_file_others_can_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sources.toml"
            target.write_text(
                '[discogs]\ntoken = "<discogs-token>"\n', encoding="utf-8", newline="\n"
            )
            os.chmod(target, 0o644)
            with self.assertRaises(ConfigError) as caught:
                tsc.load_sources(target, {})
            self.assertIn("owner", str(caught.exception))
            self.assertNotIn("discogs-token", str(caught.exception))
            os.chmod(target, 0o600)
            self.assertTrue(tsc.load_sources(target, {}).is_on(SourceName.DISCOGS))

    def test_load_defaults_when_the_default_file_is_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config = tsc.load_sources(None, {"XDG_CONFIG_HOME": tmp})
            self.assertEqual(config, tsc.parse_sources(""))
            self.assertEqual(
                tsc.default_sources_path({"XDG_CONFIG_HOME": tmp}),
                Path(tmp) / "tagsmith" / "sources.toml",
            )
            with self.assertRaises(ConfigError):
                tsc.load_sources(Path(tmp) / "absent.toml", {})

    def test_load_refuses_unreadable_oversized_and_non_utf8_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            # A folder where the file should be: stat works, reading refuses.
            as_dir = folder / "dir.toml"
            as_dir.mkdir()
            os.chmod(as_dir, 0o700)
            with self.assertRaises(ConfigError):
                tsc.load_sources(as_dir, {})
            binary = folder / "bin.toml"
            binary.write_bytes(b"\xff\xfe\x00")
            os.chmod(binary, 0o600)
            with self.assertRaises(ConfigError):
                tsc.load_sources(binary, {})
            big = folder / "big.toml"
            big.write_text(
                "# " + "x" * tsc.MAX_SOURCES_BYTES + "\n",
                encoding="utf-8",
                newline="\n",
            )
            os.chmod(big, 0o600)
            with self.assertRaises(ConfigError) as caught:
                tsc.load_sources(big, {})
            self.assertIn("exceeds", str(caught.exception))

    @unittest.skipUnless(os.name == "posix", "a character device needs POSIX")
    def test_load_refuses_a_file_that_is_not_regular(self) -> None:
        with self.assertRaises(ConfigError) as caught:
            tsc.load_sources(Path(os.devnull), {})
        self.assertIn("not a regular file", str(caught.exception))

    def test_load_refuses_a_non_regular_stat_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sources.toml"
            target.write_text("", encoding="utf-8", newline="\n")
            fake = mock.Mock(st_mode=stat.S_IFCHR | 0o600)
            with (
                mock.patch.object(tsc.os, "fstat", return_value=fake),
                self.assertRaises(ConfigError) as caught,
            ):
                tsc.load_sources(target, {})
            self.assertIn("not a regular file", str(caught.exception))

    def test_load_reports_an_open_failure_other_than_absence(self) -> None:
        with mock.patch.object(
            tsc.ak_files,
            "read_regular_with_mode",
            side_effect=PermissionError("denied"),
        ):
            with self.assertRaises(ConfigError):
                tsc.load_sources(Path("sources.toml"), {})

    def test_load_refuses_symlinked_sources_and_chosen_sees_broken_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "real.toml"
            real.write_text("", encoding="utf-8", newline="\n")
            link = root / "sources.toml"
            _symlink_or_skip(self, link, real)
            with self.assertRaises(ConfigError):
                tsc.load_sources(link, {})
            broken = root / "sub" / "sources.toml"
            broken.parent.mkdir()
            _symlink_or_skip(self, broken, root / "missing.toml")
            rules = broken.with_name("rules.toml")
            self.assertEqual(tsc.chosen_sources_path(None, rules), broken)

    def test_load_skips_the_mode_check_off_posix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "sources.toml"
            target.write_text("", encoding="utf-8", newline="\n")
            os.chmod(target, 0o644)
            with mock.patch.object(tsc.os, "name", "nt"):
                self.assertEqual(tsc.load_sources(target, {}), tsc.parse_sources(""))


if __name__ == "__main__":
    unittest.main()
