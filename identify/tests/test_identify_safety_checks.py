"""Tests for `identify` frame mapping, proposal preservation, diffs, and User-Agent."""

from __future__ import annotations

import dataclasses
import json
import sys
import tempfile
import unittest
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

from mutagen import id3 as mid3

_IDENTIFY_ROOT = Path(__file__).resolve().parents[1]
_ALBUM_TESTS = _IDENTIFY_ROOT.parent / "album" / "tests"
for _path in (str(_ALBUM_TESTS), str(_IDENTIFY_ROOT), str(_IDENTIFY_ROOT / "src")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import identify  # noqa: E402
import ik_models  # noqa: E402
import mp3_fixtures as mf  # noqa: E402
import run_lock  # noqa: E402
import ti_apply  # noqa: E402
import ti_config  # noqa: E402
import ti_frames  # noqa: E402
import ti_modes  # noqa: E402
import ti_proposal  # noqa: E402
import ts_rules  # noqa: E402
from ts_errors import ConfigError  # noqa: E402


def _make_release(
    mbid: str = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    *,
    artist: str = "Various Artists",
    is_compilation: bool = False,
    recording_id: str = "11111111-1111-1111-1111-111111111111",
    artist_sort: str = "Punk, Daft",
    album_artist_sort: str = "Various Artists",
    artist_id: str = "55555555-5555-5555-5555-555555555555",
    album_artist_id: str = "66666666-6666-6666-6666-666666666666",
    release_group_id: str = "77777777-7777-7777-7777-777777777777",
    track_id: str = "22222222-2222-2222-2222-222222222222",
) -> ik_models.ReleaseCandidate:
    return ik_models.ReleaseCandidate(
        mbid=mbid,
        title="Comp Album",
        artist=artist,
        date="2001-03-12",
        country="US",
        media_format="CD",
        status="Official",
        track_count=1,
        disc_count=1,
        score=0.95,
        genre="Electronic",
        is_compilation=is_compilation,
        artist_id=artist_id,
        album_artist_id=album_artist_id,
        album_artist_sort=album_artist_sort,
        release_group_id=release_group_id,
        tracks=(
            ik_models.ReleaseTrack(
                position=1,
                disc_number=1,
                title="Track One",
                artist="Track Artist",
                duration_seconds=180.0,
                recording_id=recording_id,
                track_id=track_id,
                artist_id=artist_id,
                artist_sort=artist_sort,
            ),
        ),
    )


class TestTiFramesSafety(unittest.TestCase):
    """Compilation artist, multi-value TCON, and empty recording_id UFID handling."""

    def test_compilation_artist_honors_custom_rule_for_generic_va(self) -> None:
        base_rules = ts_rules.default_rules()
        custom_naming = dataclasses.replace(base_rules.naming, compilation_artist="VA")
        rules = dataclasses.replace(base_rules, naming=custom_naming)
        rel_va = _make_release(artist="Various Artists", is_compilation=True)
        ctx_va = ti_frames.FrameContext(
            rel_va, {1: 1}, 1, rules, ti_config.IdentifySettings()
        )
        self.assertEqual(ti_frames.album_artist_for(ctx_va, rel_va.tracks[0]), "VA")

        # Non-generic compilation artist (e.g. DJ mix) is preserved.
        rel_dj = _make_release(artist="DJ Shadow", is_compilation=True)
        ctx_dj = ti_frames.FrameContext(
            rel_dj, {1: 1}, 1, rules, ti_config.IdentifySettings()
        )
        self.assertEqual(
            ti_frames.album_artist_for(ctx_dj, rel_dj.tracks[0]), "DJ Shadow"
        )

    def test_tcon_reads_all_non_empty_entries_under_keep_existing(self) -> None:
        rel = _make_release(artist="Artist", is_compilation=False)
        ctx = ti_frames.FrameContext(
            rel,
            {1: 1},
            1,
            ts_rules.default_rules(),
            ti_config.IdentifySettings(genre_policy="keep_existing"),
        )
        tags = mid3.ID3()
        tags.add(mid3.TCON(encoding=3, text=["", "Rock", "Indie"]))
        ti_frames.apply_release_frames(tags, ctx, rel.tracks[0])
        # Existing non-empty genres must NOT be clobbered by release genre "Electronic".
        self.assertEqual(tags.getall("TCON")[0].text, ["", "Rock", "Indie"])

    def test_empty_recording_id_removes_stale_ufid(self) -> None:
        rel = _make_release(artist="Artist", recording_id="")
        ctx = ti_frames.FrameContext(
            rel,
            {1: 1},
            1,
            ts_rules.default_rules(),
            ti_config.IdentifySettings(write_musicbrainz_ids=True),
        )
        tags = mid3.ID3()
        tags.add(mid3.UFID(owner="http://musicbrainz.org", data=b"stale-id"))
        changes = ti_frames.apply_release_frames(tags, ctx, rel.tracks[0])
        self.assertIsNone(tags.get("UFID:http://musicbrainz.org"))
        self.assertIn("UFID:http://musicbrainz.org: removed", changes)


class TestTiApplyProposalPreservation(unittest.TestCase):
    """Unrelated `--mbid` must not clear `.proposal/`; proposal-derived apply does."""

    def test_unrelated_mbid_keeps_proposal_while_matching_mbid_clears_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve() / "Album"
            album.mkdir()
            mf.write_mp3(album / "01.mp3", {"TIT2": "Old", "TPE1": "Old"})
            saved_rel = _make_release(mbid="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
            probe = ik_models.TrackProbe(
                path="01.mp3", artist="Old", album="", title="Old", track_number=1
            )
            proposal = ti_proposal.build_proposal(
                album,
                ik_models.IdentifyResult(probes=(probe,), candidates=(saved_rel,)),
            )
            ti_proposal.save_proposal(album, proposal)

            unrelated_mbid = "99999999-9999-9999-9999-999999999999"

            def fake_mb_fetch(
                url: str, _timeout: float, _headers: Mapping[str, str]
            ) -> bytes:
                mbid_val = (
                    unrelated_mbid
                    if unrelated_mbid in url
                    else "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
                )
                return json.dumps(
                    {
                        "id": mbid_val,
                        "title": "Explicit Album",
                        "date": "2020-01-01",
                        "country": "US",
                        "status": "Official",
                        "artist-credit": [
                            {"name": "Artist", "artist": {"id": "a1", "name": "Artist"}}
                        ],
                        "media": [
                            {
                                "position": 1,
                                "format": "CD",
                                "tracks": [
                                    {
                                        "id": "t1",
                                        "position": 1,
                                        "title": "Track One",
                                        "recording": {"id": "r1", "length": 180000},
                                    }
                                ],
                            }
                        ],
                    }
                ).encode("utf-8")

            wiring = ti_apply.ApplyWiring(
                acquire_lock=run_lock.acquire,
                now=lambda: datetime(2026, 12, 27, 12, 0, tzinfo=UTC),
                fetch_fn=fake_mb_fetch,
                sleep_fn=lambda _s: None,
            )

            # Applying an unrelated --mbid leaves .proposal/ intact.
            rep_unrel = ti_apply.apply_release(
                album,
                rules=ts_rules.default_rules(),
                settings=ti_config.IdentifySettings(),
                wiring=wiring,
                dry_run=False,
                mbid=unrelated_mbid,
            )
            self.assertFalse(rep_unrel.proposal_cleared)
            self.assertIsNotNone(ti_proposal.load_proposal(album))

            # Applying the candidate's own MBID clears .proposal/.
            rep_match = ti_apply.apply_release(
                album,
                rules=ts_rules.default_rules(),
                settings=ti_config.IdentifySettings(),
                wiring=wiring,
                dry_run=False,
                mbid=saved_rel.mbid,
            )
            self.assertTrue(rep_match.proposal_cleared)
            self.assertIsNone(ti_proposal.load_proposal(album))

            # Applying --mbid when no proposal exists -> proposal_cleared is False.
            rep_no_prop = ti_apply.apply_release(
                album,
                rules=ts_rules.default_rules(),
                settings=ti_config.IdentifySettings(),
                wiring=wiring,
                dry_run=False,
                mbid=unrelated_mbid,
            )
            self.assertFalse(rep_no_prop.proposal_cleared)

            # Corrupt .proposal/proposal.json during explicit --mbid apply is ignored.
            prop_dir = ti_proposal.proposal_dir(album)
            prop_dir.mkdir(parents=True, exist_ok=True)
            (prop_dir / ti_proposal.PROPOSAL_RECORD).write_bytes(b"{corrupt")
            rep_corrupt = ti_apply.apply_release(
                album,
                rules=ts_rules.default_rules(),
                settings=ti_config.IdentifySettings(),
                wiring=wiring,
                dry_run=False,
                mbid=unrelated_mbid,
            )
            self.assertFalse(rep_corrupt.proposal_cleared)


class TestTrackDiffExtraFields(unittest.TestCase):
    """`TrackDiff.extra_fields` exposes TPE2, TCMP, TSOP, TSO2, UFID, and MBIDs."""

    def test_compute_track_diffs_populates_and_round_trips_extra_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp).resolve() / "Album"
            album.mkdir()
            mf.write_mp3(album / "01.mp3", {"TIT2": "Old"})
            rel = _make_release(is_compilation=True)
            probe = ik_models.TrackProbe(
                path="01.mp3", artist="", album="", title="Old", track_number=1
            )
            diffs = ti_proposal.compute_track_diffs(album, (probe,), rel)
            self.assertEqual(len(diffs), 1)
            extra = diffs[0].extra_fields
            joined = "\n".join(extra)
            for expected in (
                "TPE2:",
                "TCMP: 1",
                "TSOP:",
                "TSO2:",
                "UFID:http://musicbrainz.org:",
                "TXXX:MusicBrainz Album Id:",
                "TXXX:MusicBrainz Artist Id:",
                "TXXX:MusicBrainz Album Artist Id:",
                "TXXX:MusicBrainz Release Group Id:",
                "TXXX:MusicBrainz Release Track Id:",
            ):
                self.assertIn(expected, joined)

            # JSON round-trip preserves extra_fields.
            raw = diffs[0].to_dict()
            reloaded = ti_proposal.TrackDiff.from_dict(raw)
            self.assertEqual(reloaded.extra_fields, extra)

            # Legacy JSON without extra_fields defaults to ().
            legacy = dict(raw)
            legacy.pop("extra_fields")
            self.assertEqual(ti_proposal.TrackDiff.from_dict(legacy).extra_fields, ())

            # write_musicbrainz_ids=False omits UFID and TXXX:MusicBrainz * entries.
            diffs_no_mbid = ti_proposal.compute_track_diffs(
                album, (probe,), rel, write_musicbrainz_ids=False
            )
            self.assertFalse(
                any(
                    entry.startswith(("UFID:", "TXXX:MusicBrainz"))
                    for entry in diffs_no_mbid[0].extra_fields
                )
            )

            # build_proposal honors write_musicbrainz_ids=False and compilation_artist.
            result = ik_models.IdentifyResult(probes=(probe,), candidates=(rel,))
            prop_custom = ti_proposal.build_proposal(
                album,
                result,
                write_musicbrainz_ids=False,
                compilation_artist="Compilations",
            )
            self.assertFalse(
                any(
                    entry.startswith(("UFID:", "TXXX:MusicBrainz"))
                    for entry in prop_custom.diffs[0].extra_fields
                )
            )
            # Release has artist="Various Artists" -> compilation_artist replaces it.
            self.assertIn("TPE2: Compilations", prop_custom.diffs[0].extra_fields)

            # Non-generic compilation artist is preserved.
            named_rel = dataclasses.replace(rel, artist="DJ Shadow")
            named_diffs = ti_proposal.compute_track_diffs(
                album, (probe,), named_rel, compilation_artist="Compilations"
            )
            self.assertIn("TPE2: DJ Shadow", named_diffs[0].extra_fields)

            # Case-folded "various artists" on a compilation uses compilation_artist.
            va_rel = dataclasses.replace(rel, artist="various artists")
            va_diffs = ti_proposal.compute_track_diffs(
                album, (probe,), va_rel, compilation_artist="Compilations"
            )
            self.assertIn("TPE2: Compilations", va_diffs[0].extra_fields)

            # Empty release artist on a compilation uses compilation_artist.
            empty_va = dataclasses.replace(rel, artist="  ")
            empty_diffs = ti_proposal.compute_track_diffs(
                album, (probe,), empty_va, compilation_artist="Compilations"
            )
            self.assertIn("TPE2: Compilations", empty_diffs[0].extra_fields)

            # Multi-value TCON frames are joined with "; " (matching ti_frames).
            from mutagen.id3 import ID3, TCON

            id3 = ID3(album / "01.mp3")
            id3.delall("TCON")
            id3.add(TCON(encoding=3, text=["Rock", "Indie"]))
            id3.save(album / "01.mp3", v2_version=4)
            current = ti_proposal.read_current_tag_values(album / "01.mp3")
            self.assertEqual(current["genre"], "Rock; Indie")

            # Invalid extra_fields raises ValueError.
            bad = dict(raw)
            bad["extra_fields"] = [123]
            with self.assertRaises(ValueError):
                ti_proposal.TrackDiff.from_dict(bad)


class TestContactUserAgent(unittest.TestCase):
    """`ti_config` and `ti_modes` honor `contact` from `sources.toml` in User-Agent."""

    def test_load_contact_and_user_agent_format(self) -> None:
        self.assertEqual(ti_config.user_agent("1.2.3", None), "tagsmith/1.2.3")
        self.assertEqual(
            ti_config.user_agent("1.2.3", "ops@example.com"),
            "tagsmith/1.2.3 ( ops@example.com )",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            env = {"XDG_CONFIG_HOME": str(root)}
            self.assertIsNone(ti_config.load_contact(None, environ=env))

            sources = root / "tagsmith" / "sources.toml"
            sources.parent.mkdir(parents=True)
            sources.write_bytes(b'contact = "ops@example.com"\n')
            self.assertEqual(
                ti_config.load_contact(None, environ=env), "ops@example.com"
            )

            no_contact = root / "empty.toml"
            no_contact.write_bytes(b"")
            self.assertIsNone(ti_config.load_contact(no_contact, environ=env))

            bad = root / "bad.toml"
            bad.write_bytes(b'contact = "   "\n')
            with self.assertRaises(ConfigError):
                ti_config.load_contact(bad, environ=env)

            bad_toml = root / "bad_toml.toml"
            bad_toml.write_bytes(b"not valid = [toml\n")
            with self.assertRaises(ConfigError):
                ti_config.load_contact(bad_toml, environ=env)

            bad_utf8 = root / "bad_utf8.toml"
            bad_utf8.write_bytes(b"\xff\xfe")
            with self.assertRaises(ConfigError):
                ti_config.load_contact(bad_utf8, environ=env)

            too_big = root / "big.toml"
            too_big.write_bytes(b"#" * (ti_config.MAX_SOURCES_BYTES + 10))
            with self.assertRaises(ConfigError):
                ti_config.load_contact(too_big, environ=env)

    def test_modes_find_sends_contact_in_user_agent_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "Album"
            album.mkdir()
            mf.write_mp3(album / "01.mp3", {"TIT2": "Song", "TPE1": "Artist"})
            sources = root / "sources.toml"
            sources.write_bytes(b'contact = "ops@example.com"\n')
            sources.chmod(0o600)

            seen_ua: list[str] = []

            def fake_fetch(
                _url: str, _timeout: float, headers: Mapping[str, str]
            ) -> bytes:
                seen_ua.append(headers.get("User-Agent", ""))
                return json.dumps({"releases": []}).encode("utf-8")

            wiring = ti_modes.Wiring(
                acquire_lock=run_lock.acquire,
                now=lambda: datetime(2026, 12, 27, 12, 0, tzinfo=UTC),
                environ={"XDG_CONFIG_HOME": str(root / "xdg")},
                version="0.5.0",
                fetch_fn=fake_fetch,
                sleep_fn=lambda _s: None,
                which_fn=lambda _n: None,
                albumsmith_secrets_path=root / "no-secrets.toml",
            )
            out_lines: list[str] = []
            err_lines: list[str] = []
            parser = identify.build_parser("identify")
            args = parser.parse_args(
                ["--album", str(album), "--mode", "find", "--sources", str(sources)]
            )
            code = ti_modes.dispatch(
                args, wiring, "identify", err_lines.append, out_lines.append
            )
            self.assertEqual(code, 0)
            self.assertTrue(seen_ua)
            self.assertEqual(seen_ua[0], "tagsmith/0.5.0 ( ops@example.com )")
            self.assertNotIn("github.com/tagsmith", seen_ua[0])


if __name__ == "__main__":  # pragma: no cover - direct test invocation
    unittest.main()
