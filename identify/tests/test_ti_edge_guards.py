"""Tests for `identify` proposal path validation, frame guards, and apply edges."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import ti_located  # noqa: E402, F401 - puts shared libraries on sys.path
import ak_files  # noqa: E402 - follows ti_located bootstrap
import ik_models  # noqa: E402 - follows ti_located bootstrap
import ti_apply  # noqa: E402 - follows ti_located bootstrap
import ti_config  # noqa: E402 - follows ti_located bootstrap
import ti_frames  # noqa: E402 - follows ti_located bootstrap
import ti_modes  # noqa: E402 - follows ti_located bootstrap
import ti_proposal  # noqa: E402 - follows ti_located bootstrap
import ts_rules  # noqa: E402 - follows ti_located bootstrap
from mutagen.id3 import ID3  # noqa: E402 - follows ti_located bootstrap
from ts_errors import ConfigError  # noqa: E402 - follows ti_located bootstrap
from ts_records import OutcomeStatus  # noqa: E402 - follows ti_located bootstrap

_AUDIO = b"\xff\xfb\x90\x00" + b"\x00" * 413
_MBID = "11111111-1111-1111-1111-111111111111"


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


class IdentifyEdgeGuardsTest(unittest.TestCase):
    """Verify proposal path validation, config checks, and apply/mode edge cases."""

    def test_from_dict_rejects_traversal_and_absolute_probe_paths(self) -> None:
        base = ti_proposal.IdentifyProposal(
            schema=1,
            selected_index=0,
            auto_pick_mbid=None,
            degraded_reason=None,
            candidates=(),
            probes=(ik_models.TrackProbe(path="01.mp3"),),
            diffs=(),
        ).to_dict()
        for bad in ("../escape.mp3", "/etc/passwd", "C:/Windows/win.ini", "a\\b.mp3"):
            doc = dict(base)
            doc["probes"] = [{"path": bad}]
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                ti_proposal.IdentifyProposal.from_dict(doc)

    def test_compute_track_diffs_rejects_outside_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            album.mkdir()
            rel = ik_models.ReleaseCandidate(
                mbid=_MBID,
                title="Album",
                artist="Artist",
                tracks=(
                    ik_models.ReleaseTrack(
                        position=1, disc_number=1, title="One", artist="Artist"
                    ),
                ),
            )
            probes = (ik_models.TrackProbe(path="../escape.mp3"),)
            with self.assertRaises(ak_files.OutsideRunFolderError):
                ti_proposal.compute_track_diffs(album, probes, rel)

    def test_sources_refuses_symlink_and_chosen_sees_broken_link(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "real.toml"
            real.write_text('acoustid_api_key = "k"\n', encoding="utf-8", newline="\n")
            link = root / "sources.toml"
            _symlink_or_skip(self, link, real)
            with self.assertRaises(ConfigError):
                ti_config.load_acoustid_key(link)
            broken = root / "sub" / "sources.toml"
            broken.parent.mkdir()
            _symlink_or_skip(self, broken, root / "missing.toml")
            self.assertEqual(
                ti_config.chosen_sources_path(None, broken.with_name("rules.toml")),
                broken,
            )

    def test_apply_passes_resolved_mbid_to_should_clear_proposal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            album.mkdir()
            (album / "01.mp3").write_bytes(_AUDIO)
            rel = ik_models.ReleaseCandidate(
                mbid=_MBID,
                title="Album",
                artist="Artist",
                tracks=(
                    ik_models.ReleaseTrack(
                        position=1, disc_number=1, title="One", artist="Artist"
                    ),
                ),
            )
            proposal = ti_proposal.IdentifyProposal(
                schema=1,
                selected_index=0,
                auto_pick_mbid=_MBID,
                degraded_reason=None,
                candidates=(rel,),
                probes=(ik_models.TrackProbe(path="01.mp3"),),
                diffs=(),
            )
            ti_proposal.save_proposal(album, proposal)
            wiring = ti_apply.ApplyWiring(
                acquire_lock=lambda _p: _NullLock(),
                now=lambda: datetime(2026, 12, 15, tzinfo=UTC),
            )
            with mock.patch.object(ti_apply, "_resolve_release", return_value=rel):
                report = ti_apply.apply_release(
                    album,
                    rules=ts_rules.default_rules(),
                    settings=ti_config.IdentifySettings(),
                    wiring=wiring,
                    dry_run=False,
                    mbid=f"https://musicbrainz.org/release/{_MBID}",
                )
            self.assertTrue(report.proposal_cleared)

    def test_preview_isolates_per_track_error_and_rejects_non_ascii_recording_id(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            album.mkdir()
            (album / "01.mp3").write_bytes(_AUDIO)
            (album / "02.mp3").write_bytes(_AUDIO)
            bad_track = ik_models.ReleaseTrack(
                position=1,
                disc_number=1,
                title="One",
                artist="Artist",
                recording_id="café-non-ascii",
            )
            good_track = ik_models.ReleaseTrack(
                position=2,
                disc_number=1,
                title="Two",
                artist="Artist",
            )
            rel = ik_models.ReleaseCandidate(
                mbid=_MBID,
                title="Album",
                artist="Artist",
                tracks=(bad_track, good_track),
            )
            ctx = ti_frames.FrameContext(
                rel, {1: 2}, 1, ts_rules.default_rules(), ti_config.IdentifySettings()
            )
            with self.assertRaises(ValueError):
                ti_frames.apply_release_frames(ID3(), ctx, bad_track)
            pairs = [
                (ik_models.TrackProbe(path="01.mp3"), bad_track),
                (ik_models.TrackProbe(path="02.mp3"), good_track),
            ]
            report = ti_apply._preview_pairs(album, pairs, ctx)
            self.assertEqual(report.outcomes[0][1].status, OutcomeStatus.ERROR)
            self.assertEqual(report.outcomes[1][1].status, OutcomeStatus.CHANGED)

    def test_offline_apply_mode_skips_load_contact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            album = Path(tmp) / "album"
            album.mkdir()
            (album / "01.mp3").write_bytes(_AUDIO)
            rel = ik_models.ReleaseCandidate(
                mbid=_MBID,
                title="Album",
                artist="Artist",
                tracks=(
                    ik_models.ReleaseTrack(
                        position=1, disc_number=1, title="One", artist="Artist"
                    ),
                ),
            )
            proposal = ti_proposal.IdentifyProposal(
                schema=1,
                selected_index=0,
                auto_pick_mbid=_MBID,
                degraded_reason=None,
                candidates=(rel,),
                probes=(ik_models.TrackProbe(path="01.mp3"),),
                diffs=(),
            )
            ti_proposal.save_proposal(album, proposal)
            wiring = ti_modes.Wiring(
                environ={"XDG_CONFIG_HOME": str(Path(tmp) / "cfg")},
                acquire_lock=lambda _p: _NullLock(),
                now=lambda: datetime(2026, 12, 15, tzinfo=UTC),
                version="1.0.0",
            )
            import argparse

            args = argparse.Namespace(
                album=album,
                rules=None,
                dry_run=True,
                mbid=None,
                candidate=None,
                progress_lines=False,
                json=False,
                changed_list=None,
            )
            with mock.patch.object(
                ti_config, "load_contact", side_effect=AssertionError("should not run")
            ):
                code = ti_modes._run_apply(
                    args,
                    wiring,
                    prog="identify",
                    notice=lambda _s: None,
                    write_stdout=lambda _s: None,
                )
            self.assertEqual(code, 0)
            # expected_mbid mismatch raises TagsmithError under lock
            apply_wiring = ti_apply.ApplyWiring(
                acquire_lock=lambda _p: _NullLock(),
                now=lambda: datetime(2026, 12, 15, tzinfo=UTC),
                user_agent="test",
            )
            with self.assertRaises(ti_apply.TagsmithError):
                ti_apply._resolve_release(
                    album,
                    mbid=None,
                    candidate_index=0,
                    wiring=apply_wiring,
                    expected_mbid="00000000-0000-0000-0000-000000000000",
                )


class _NullLock:
    """No-op lock context for in-process apply tests."""

    def release(self) -> None:
        """Release the no-op lock."""


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
