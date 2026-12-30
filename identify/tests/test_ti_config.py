"""Tests for `ti_config`: `[identify]` rules parsing and AcoustID key loading."""

from __future__ import annotations

import contextlib
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_IDENTIFY_ROOT = Path(__file__).resolve().parents[1]
if str(_IDENTIFY_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_IDENTIFY_ROOT / "src"))

import ti_located  # noqa: E402, F401 - puts album/src and shared libs on sys.path
import ti_config  # noqa: E402
from ts_errors import ConfigError  # noqa: E402


def _patch_fstat_mode(mode: int) -> contextlib.AbstractContextManager[object]:
    """Patch `os.fstat` to keep real `st_ino`/`st_dev` while overriding `st_mode`."""
    real_fstat = os.fstat

    def _wrapped(fd: int) -> SimpleNamespace:
        st = real_fstat(fd)
        return SimpleNamespace(st_mode=mode, st_ino=st.st_ino, st_dev=st.st_dev)

    return mock.patch.object(os, "fstat", side_effect=_wrapped)


class TiConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_load_identify_settings_defaults_when_missing(self) -> None:
        env = {"XDG_CONFIG_HOME": str(self.root / "xdg")}
        settings = ti_config.load_identify_settings(None, environ=env)
        self.assertEqual(settings, ti_config.IdentifySettings())
        self.assertEqual(settings.auto_pick_min_score, 0.85)
        self.assertEqual(settings.auto_pick_margin, 0.10)
        self.assertEqual(settings.preferred_countries, ())
        self.assertEqual(settings.preferred_formats, ())
        self.assertEqual(settings.genre_policy, "keep_existing")
        self.assertTrue(settings.write_musicbrainz_ids)
        self.assertFalse(settings.auto_apply)

    def test_load_identify_settings_parses_custom_values(self) -> None:
        rules = self.root / "rules.toml"
        rules.write_text(
            """
schema = 1

[identify]
auto_pick_min_score = 0.90
auto_pick_margin = 0.15
preferred_countries = ["US", "GB"]
preferred_formats = ["Digital Media", "CD"]
genre_policy = "musicbrainz"
write_musicbrainz_ids = false
auto_apply = true
""",
            encoding="utf-8",
            newline="\n",
        )
        settings = ti_config.load_identify_settings(rules)
        self.assertEqual(settings.auto_pick_min_score, 0.90)
        self.assertEqual(settings.auto_pick_margin, 0.15)
        self.assertEqual(settings.preferred_countries, ("US", "GB"))
        self.assertEqual(settings.preferred_formats, ("Digital Media", "CD"))
        self.assertEqual(settings.genre_policy, "musicbrainz")
        self.assertFalse(settings.write_musicbrainz_ids)
        self.assertTrue(settings.auto_apply)

    def test_load_identify_settings_rejects_invalid_values(self) -> None:
        cases = (
            "[identify]\nunknown_key = true\n",
            "[identify]\nauto_pick_min_score = 1.5\n",
            "[identify]\nauto_pick_min_score = true\n",
            "[identify]\nauto_pick_margin = -0.1\n",
            '[identify]\npreferred_countries = [""]\n',
            "[identify]\npreferred_formats = [123]\n",
            '[identify]\ngenre_policy = "overwrite_all"\n',
            '[identify]\nwrite_musicbrainz_ids = "yes"\n',
            "[identify]\nauto_apply = 1\n",
            'identify = "not a table"\n',
        )
        for body in cases:
            with self.subTest(body=body):
                rules = self.root / "bad.toml"
                rules.write_text(
                    f"schema = 1\n\n{body}", encoding="utf-8", newline="\n"
                )
                with self.assertRaises(ConfigError):
                    ti_config.load_identify_settings(rules)

    def test_sources_toml_permissions_and_fallback(self) -> None:
        sources = self.root / "sources.toml"
        secrets = self.root / "albumsmith" / "secrets.toml"
        secrets.parent.mkdir(parents=True)
        sources_secret = "src-key-0001"
        fallback_secret = "alb-key-0002"

        # 1. Absent both -> None.
        self.assertIsNone(
            ti_config.load_acoustid_key(
                None,
                environ={"XDG_CONFIG_HOME": str(self.root / "empty-xdg")},
                albumsmith_secrets_path=self.root / "missing-secrets.toml",
            )
        )

        # 2. Reads acoustid_api_key from sources.toml directly (mode 0o600 on POSIX).
        sources.write_text(
            f'acoustid_api_key = "{sources_secret}"\n[discogs]\nenabled = false\n',
            encoding="utf-8",
            newline="\n",
        )
        secrets.write_text(
            f'acoustid_api_key = "{fallback_secret}"\n',
            encoding="utf-8",
            newline="\n",
        )
        with (
            mock.patch.object(ti_config, "_is_posix", return_value=True),
            _patch_fstat_mode(stat.S_IFREG | 0o600),
        ):
            self.assertEqual(
                ti_config.load_acoustid_key(sources, albumsmith_secrets_path=secrets),
                sources_secret,
            )

        # 3. Falls back to AlbumSmith secrets.toml when sources.toml omits the key.
        sources.write_text("[apple]\nenabled = true\n", encoding="utf-8", newline="\n")
        with (
            mock.patch.object(ti_config, "_is_posix", return_value=True),
            _patch_fstat_mode(stat.S_IFREG | 0o600),
        ):
            self.assertEqual(
                ti_config.load_acoustid_key(sources, albumsmith_secrets_path=secrets),
                fallback_secret,
            )

        # 4. Also falls back via XDG_CONFIG_HOME/albumsmith/secrets.toml when paths omitted.
        xdg = self.root / "xdg"
        xdg_secrets = xdg / "albumsmith" / "secrets.toml"
        xdg_secrets.parent.mkdir(parents=True)
        xdg_secrets.write_text(
            f'acoustid_api_key = "{fallback_secret}"\n',
            encoding="utf-8",
            newline="\n",
        )
        with (
            mock.patch.object(ti_config, "_is_posix", return_value=True),
            _patch_fstat_mode(stat.S_IFREG | 0o600),
        ):
            self.assertEqual(
                ti_config.load_acoustid_key(
                    None, environ={"XDG_CONFIG_HOME": str(xdg)}
                ),
                fallback_secret,
            )

        # 5. Refuses world/group-readable sources.toml on POSIX without leaking key.
        sources.write_text(
            f'acoustid_api_key = "{sources_secret}"\n',
            encoding="utf-8",
            newline="\n",
        )
        for bad_mode in (0o644, 0o640, 0o604):
            with (
                self.subTest(target="sources", mode=oct(bad_mode)),
                mock.patch.object(ti_config, "_is_posix", return_value=True),
                _patch_fstat_mode(stat.S_IFREG | bad_mode),
                self.assertRaises(ConfigError) as caught,
            ):
                ti_config.load_acoustid_key(sources, albumsmith_secrets_path=secrets)
            self.assertIn("600", str(caught.exception))
            self.assertNotIn(sources_secret, str(caught.exception))

        # 6. Refuses world/group-readable AlbumSmith secrets.toml on POSIX without leaking key.
        sources.write_text("[apple]\nenabled = true\n", encoding="utf-8", newline="\n")
        modes = iter([stat.S_IFREG | 0o600, stat.S_IFREG | 0o644])
        real_fstat = os.fstat

        def _next_fstat(fd: int) -> SimpleNamespace:
            st = real_fstat(fd)
            return SimpleNamespace(
                st_mode=next(modes), st_ino=st.st_ino, st_dev=st.st_dev
            )

        with (
            mock.patch.object(ti_config, "_is_posix", return_value=True),
            mock.patch.object(os, "fstat", side_effect=_next_fstat),
            self.assertRaises(ConfigError) as caught,
        ):
            ti_config.load_acoustid_key(sources, albumsmith_secrets_path=secrets)
        self.assertIn("600", str(caught.exception))
        self.assertNotIn(fallback_secret, str(caught.exception))

    def test_acoustid_key_errors_never_leak_secret(self) -> None:
        sources = self.root / "sources.toml"
        sources.write_text('acoustid_api_key = "   "\n', encoding="utf-8", newline="\n")
        sources.chmod(0o600)
        with self.assertRaises(ConfigError) as caught:
            ti_config.load_acoustid_key(sources)
        self.assertIn("non-empty", str(caught.exception))

        sentinel = "tok-leak-probe-0099"
        sources.write_text(
            f'acoustid_api_key = "{sentinel}\n', encoding="utf-8", newline="\n"
        )
        sources.chmod(0o600)
        with self.assertRaises(ConfigError) as caught:
            ti_config.load_acoustid_key(sources)
        self.assertNotIn(sentinel, str(caught.exception))

        missing = self.root / "missing.toml"
        with self.assertRaises(ConfigError):
            ti_config.load_acoustid_key(missing)

    def test_config_edge_cases_and_helpers(self) -> None:
        # Invalid TOML and empty rules in parse_identify_settings.
        with self.assertRaises(ConfigError):
            ti_config.parse_identify_settings("identify = [unclosed")
        self.assertEqual(
            ti_config.parse_identify_settings("schema = 1\n"),
            ti_config.IdentifySettings(),
        )
        # chosen_sources_path handles explicit sources, sibling beside rules, and None.
        cfg_dir = self.root / "cfg"
        cfg_dir.mkdir()
        rules = cfg_dir / "rules.toml"
        rules.write_text("schema = 1\n", encoding="utf-8", newline="\n")
        self.assertIsNone(ti_config.chosen_sources_path(None, rules))
        sibling = cfg_dir / "sources.toml"
        sibling.write_text("[apple]\nenabled = true\n", encoding="utf-8", newline="\n")
        self.assertEqual(ti_config.chosen_sources_path(None, rules), sibling)
        explicit = self.root / "custom.toml"
        self.assertEqual(ti_config.chosen_sources_path(explicit, rules), explicit)
        # default_albumsmith_secrets_path falls back to HOME, then Path.home().
        home = self.root / "home"
        self.assertEqual(
            ti_config.default_albumsmith_secrets_path({"HOME": str(home)}),
            home / ".config" / "albumsmith" / "secrets.toml",
        )
        self.assertEqual(
            ti_config.default_albumsmith_secrets_path({}),
            Path.home() / ".config" / "albumsmith" / "secrets.toml",
        )
        # Non-regular file (directory), bad fstat mode, decode error, and oversized file.
        non_reg = self.root / "dir.toml"
        non_reg.mkdir()
        with self.assertRaises(ConfigError):
            ti_config.load_acoustid_key(non_reg)
        reg = self.root / "fake_dir.toml"
        reg.write_text('acoustid_api_key = "k"\n', encoding="utf-8", newline="\n")
        with (
            _patch_fstat_mode(stat.S_IFDIR | 0o600),
            self.assertRaises(ConfigError),
        ):
            ti_config.load_acoustid_key(reg)
        bad_utf8 = self.root / "bad_utf8.toml"
        bad_utf8.write_bytes(b"\xff\xfe")
        bad_utf8.chmod(0o600)
        with self.assertRaises(ConfigError):
            ti_config.load_acoustid_key(bad_utf8)
        huge = self.root / "huge.toml"
        huge.write_bytes(b"a" * (ti_config.MAX_SOURCES_BYTES + 1))
        huge.chmod(0o600)
        with self.assertRaises(ConfigError):
            ti_config.load_acoustid_key(huge)
        self.assertEqual(ti_config._is_posix(), os.name == "posix")
