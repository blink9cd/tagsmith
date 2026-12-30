"""Unit tests for ``td_rules_codec``: real loader validation and atomic saves."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_DOCK_DIR = _HERE.parent
_SRC_DIR = _DOCK_DIR / "src"
for _entry in (str(_HERE), str(_SRC_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import dock_case  # noqa: E402, F401 - puts dock, album, art, and shared libraries on sys.path
import atomic_write  # noqa: E402 - on sys.path through dock_case
import td_rules_codec  # noqa: E402 - dock/src inserted above
from ts_errors import ConfigError  # noqa: E402 - on sys.path through dock_case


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


class RulesCodecValidationTest(unittest.TestCase):
    """Real loader validation through both ``ts_rules`` and ``ta_rules``."""

    def test_valid_rules_with_art_section_round_trips_cleanly(self) -> None:
        sample = (
            "schema = 1\n\n"
            "[fields]\n"
            'keep = ["TCOM", "TXXX:MusicBrainz *"]\n'
            'remove = ["TENC", "PRIV:*"]\n\n'
            "[[fields.remove_if]]\n"
            'key = "COMM"\n'
            'pattern = "(?i)^ripped by "\n\n'
            "[characters]\n"
            'preset = "keys_and_accents"\n'
            'compatibility = "fix"\n'
            'curly_quotes = "report"\n'
            'dashes_ellipsis = "fix"\n'
            'invisible = "fix"\n'
            'accents = "ignore"\n'
            'keep_values = ["Björk"]\n\n'
            "[consistency]\n"
            "rename_tracks = true\n"
            'whitespace = "fix"\n'
            'capitalization = "report"\n\n'
            "[capitalization]\n"
            'exceptions = ["H2O", "AC/DC"]\n\n'
            "[art]\n"
            'fix = ["strip_metadata", "write_sidecar"]\n'
            "min_px = 1000\n"
            "ask_ratio = 0.02\n"
            "max_px = 3000\n"
            "max_bytes = 2000000\n"
            'sidecar_name = "folder"\n'
        )
        rules1, art1 = td_rules_codec.validate_rules_text(sample)
        state = td_rules_codec.rules_state_from_text(sample)
        rendered = td_rules_codec.render_rules_toml(state)
        rules2, art2 = td_rules_codec.validate_rules_text(rendered)
        self.assertEqual(rules1.digest, rules2.digest)
        self.assertEqual(art1.digest, art2.digest)

    def test_rejects_protected_frame_bad_regex_bad_art_and_bad_consistency(
        self,
    ) -> None:
        bad_cases = (
            "schema = 2\n",
            "not valid = [toml\n",
            'schema = 1\n[fields]\nremove = ["TIT2"]\n',
            'schema = 1\n[[fields.remove_if]]\nkey = "COMM"\npattern = "[unclosed"\n',
            'schema = 1\n[consistency]\nnumbering = "fix"\n',
            'schema = 1\n[consistency]\nrename_tracks = true\nfilenames = "ignore"\n',
            "schema = 1\n[art]\nmin_px = 2000\nmax_px = 1000\n",
            'schema = 1\n[art]\nsidecar_name = "bad/name"\n',
        )
        for text in bad_cases:
            with self.subTest(text=text):
                with self.assertRaises(ConfigError):
                    td_rules_codec.validate_rules_text(text)

    def test_defaults_when_no_file_exists_render_valid_toml(self) -> None:
        state = td_rules_codec.rules_state_from_text(None)
        rendered = td_rules_codec.render_rules_toml(state)
        rules, art = td_rules_codec.validate_rules_text(rendered)
        self.assertEqual(rules.schema, 1)
        self.assertEqual(art.sidecar_name, "folder")

    def test_render_rejects_malformed_form_state(self) -> None:
        bad_states: tuple[dict[str, object], ...] = (
            {"fields": "not-a-dict"},
            {"fields": {"keep": "not-a-list"}},
            {"fields": {"keep": [123]}},
            {"fields": {"remove_if": "not-a-list"}},
            {"fields": {"remove_if": ["not-a-dict"]}},
            {"consistency": {"rename_tracks": "yes"}},
            {"art": {"min_px": "not-a-number"}},
            {"art": {"ask_ratio": "bad-float"}},
        )
        for bad in bad_states:
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError):
                    td_rules_codec.render_rules_toml(bad)

    def test_health_and_genres_sections_round_trip_and_validate(self) -> None:
        sample = (
            "schema = 1\n\n"
            "[health]\n"
            "gain_target_db = 97.5\n"
            "fake_320_min_kbps = 256\n"
            "fake_320_cutoff_hz = 16000\n\n"
            "[genres]\n"
            'canonical = ["Rock", "Pop Punk"]\n\n'
            "[genres.map]\n"
            '"Punk-Pop" = "Pop Punk"\n'
            '"Hip Hop" = "Hip-Hop"\n'
        )
        rules1, art1 = td_rules_codec.validate_rules_text(sample)
        state = td_rules_codec.rules_state_from_text(sample)
        self.assertEqual(
            state["health"],
            {
                "gain_target_db": 97.5,
                "fake_320_min_kbps": 256,
                "fake_320_cutoff_hz": 16000,
            },
        )
        self.assertEqual(
            state["genres"],
            {
                "canonical": ["Rock", "Pop Punk"],
                "map": {"Punk-Pop": "Pop Punk", "Hip Hop": "Hip-Hop"},
            },
        )
        rendered = td_rules_codec.render_rules_toml(state)
        self.assertIn("[health]", rendered)
        self.assertIn("[genres]", rendered)
        self.assertIn("[genres.map]", rendered)
        rules2, art2 = td_rules_codec.validate_rules_text(rendered)
        self.assertEqual(rules1.digest, rules2.digest)
        self.assertEqual(art1.digest, art2.digest)

        bad_health_genres: tuple[dict[str, object], ...] = (
            {"health": "not-a-dict"},
            {"health": {"gain_target_db": "bad"}},
            {"health": {"fake_320_min_kbps": "bad"}},
            {"health": {"fake_320_cutoff_hz": "bad"}},
            {"genres": "not-a-dict"},
            {"genres": {"canonical": "not-a-list"}},
            {"genres": {"map": "not-a-dict"}},
            {"genres": {"map": {"Rock": 123}}},
            {"genres": {"map": {"Rock": "Rock"}}},
        )
        for bad in bad_health_genres:
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError):
                    td_rules_codec.render_rules_toml(bad)

    def test_naming_section_round_trip_omits_defaults_and_validates(self) -> None:
        # Default state omits [naming] so untouched configs stay clean.
        default_state = td_rules_codec.rules_state_from_text(None)
        self.assertEqual(
            default_state["naming"],
            {
                "track_filename": "{track:02d} - {artist} - {title}.mp3",
                "album_folder": "{album}",
                "artist_folder": "{artist}",
                "disc_folder": "Disc {disc}",
                "compilation_artist": "Various Artists",
                "fold_typable": True,
            },
        )
        self.assertNotIn("[naming]", td_rules_codec.render_rules_toml(default_state))

        sample = (
            "schema = 1\n\n"
            "[naming]\n"
            'track_filename = "{disc}-{track:02d} {title}.mp3"\n'
            'album_folder = "({year}) {album}"\n'
            'artist_folder = "{album_artist}"\n'
            'disc_folder = "CD {disc}"\n'
            'compilation_artist = "VA"\n'
            "fold_typable = false\n"
        )
        rules1, art1 = td_rules_codec.validate_rules_text(sample)
        state = td_rules_codec.rules_state_from_text(sample)
        self.assertEqual(
            state["naming"],
            {
                "track_filename": "{disc}-{track:02d} {title}.mp3",
                "album_folder": "({year}) {album}",
                "artist_folder": "{album_artist}",
                "disc_folder": "CD {disc}",
                "compilation_artist": "VA",
                "fold_typable": False,
            },
        )
        rendered = td_rules_codec.render_rules_toml(state)
        self.assertIn("[naming]", rendered)
        rules2, art2 = td_rules_codec.validate_rules_text(rendered)
        self.assertEqual(rules1.digest, rules2.digest)
        self.assertEqual(art1.digest, art2.digest)

        bad_naming: tuple[dict[str, object], ...] = (
            {"naming": "not-a-dict"},
            {"naming": {"track_filename": 123}},
            {"naming": {"track_filename": "{title}.flac"}},
            {"naming": {"fold_typable": "no"}},
        )
        for bad in bad_naming:
            with self.subTest(bad=bad):
                with self.assertRaises(ConfigError):
                    td_rules_codec.render_rules_toml(bad)


class RulesCodecAtomicSaveTest(unittest.TestCase):
    """Atomic writes via ``os.replace`` and refusal on invalid input or symlinks."""

    def test_save_creates_parent_and_replaces_atomically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            target = root / "nested" / "tagsmith" / "rules.toml"
            valid = 'schema = 1\n\n[fields]\nkeep = ["TCOM"]\n'
            rules, art = td_rules_codec.save_rules_text(target, valid)
            self.assertEqual(rules.schema, 1)
            self.assertEqual(art.min_px, 1000)
            self.assertEqual(target.read_text(encoding="utf-8"), valid)

            # Invalid update must fail without modifying the existing file.
            with self.assertRaises(ConfigError):
                td_rules_codec.save_rules_text(
                    target, 'schema = 1\n[fields]\nremove = ["TIT2"]\n'
                )
            self.assertEqual(target.read_text(encoding="utf-8"), valid)

    def test_save_refuses_symlink_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            real = root / "real.toml"
            atomic_write.replace_text(real, "schema = 1\n")
            link = root / "rules.toml"
            _symlink_or_skip(self, link, real)
            with self.assertRaises(ConfigError):
                td_rules_codec.save_rules_text(link, "schema = 1\n")

    def test_escapes_del_control_character_in_toml_strings(self) -> None:
        state = td_rules_codec.rules_state_from_text(None)
        state["capitalization"] = {"exceptions": ["A\x7fB"]}
        rendered = td_rules_codec.render_rules_toml(state)
        self.assertIn(r"\u007f", rendered)
        self.assertNotIn("\x7f", rendered)
        rules, _art = td_rules_codec.validate_rules_text(rendered)
        self.assertIn("A\x7fB", rules.capitalization.exceptions)

    def test_load_rules_for_editor_refuses_dangling_symlink_and_recovers_invalid_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            env = {"XDG_CONFIG_HOME": str(root)}
            dangling = root / "dangling.toml"
            _symlink_or_skip(self, dangling, root / "does-not-exist.toml")
            with self.assertRaises(ConfigError):
                td_rules_codec.load_rules_for_editor(dangling, env)

            broken = root / "broken.toml"
            atomic_write.replace_text(broken, "schema = 999\n")
            loaded = td_rules_codec.load_rules_for_editor(broken, env)
            self.assertEqual(loaded.path, broken)
            self.assertEqual(loaded.raw_text, "schema = 999\n")
            self.assertIsNotNone(loaded.error)

    def test_load_rules_for_editor_uses_default_or_explicit_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            env = {"XDG_CONFIG_HOME": str(root)}
            loaded = td_rules_codec.load_rules_for_editor(None, env)
            self.assertEqual(loaded.path, root / "tagsmith" / "rules.toml")
            self.assertIsNone(loaded.raw_text)
            self.assertIsNone(loaded.error)
            self.assertIn("fields", loaded.state)

            loaded.path.parent.mkdir(parents=True)
            atomic_write.replace_text(
                loaded.path, 'schema = 1\n[fields]\nremove = ["TENC"]\n'
            )
            loaded2 = td_rules_codec.load_rules_for_editor(loaded.path, env)
            self.assertEqual(loaded2.path, loaded.path)
            self.assertIsNotNone(loaded2.raw_text)
            self.assertIsNone(loaded2.error)
            self.assertEqual(
                loaded2.state["fields"],
                {"keep": [], "remove": ["TENC"], "remove_if": []},
            )


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
