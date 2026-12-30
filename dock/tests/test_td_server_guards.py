"""Tests for dock server, queue, and codec boundary guards."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from http import HTTPStatus
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE), str(_HERE.parent / "src")]

import dock_case  # noqa: E402, F401 - puts shared libraries and tools on sys.path
import ik_models  # noqa: E402 - follows td_located bootstrap
import td_identify_queue  # noqa: E402 - follows td_located bootstrap
import td_identify_server  # noqa: E402 - follows td_located bootstrap
import td_rules_page  # noqa: E402 - follows td_located bootstrap
import td_rules_server  # noqa: E402 - follows td_located bootstrap
import td_sources_codec  # noqa: E402 - follows td_located bootstrap
import td_tag_refresh  # noqa: E402 - follows td_located bootstrap
import ti_proposal  # noqa: E402 - follows td_located bootstrap

_MBID = "11111111-1111-1111-1111-111111111111"


class DockServerGuardsTest(unittest.TestCase):
    """Verify probe path validation, HTTP/CSRF guards, and codec edge cases."""

    def test_build_entry_and_fetch_mbid_handle_outside_probe_path(self) -> None:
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
            bad_proposal = ti_proposal.IdentifyProposal(
                schema=1,
                selected_index=0,
                auto_pick_mbid=None,
                degraded_reason=None,
                candidates=(rel,),
                probes=(ik_models.TrackProbe(path="../escape.mp3"),),
                diffs=(),
            )
            entry = td_identify_queue.build_entry(
                album, "album", bad_proposal, genre_policy="keep_existing"
            )
            self.assertIsNotNone(entry["error"])
            self.assertEqual(entry["candidates"], [])

            app = td_identify_server.IdentifyReviewApp(
                album=album,
                library=None,
                token="tok",
                host="127.0.0.1:9999",
                environ={},
                run_identify_fn=lambda _argv: (0, "", ""),
            )
            app._queue = [{"album": "album", "album_path": str(album)}]
            with mock.patch.object(
                ti_proposal, "load_proposal", return_value=bad_proposal
            ):
                resp = app.handle_post(
                    "/api/fetch-mbid",
                    {
                        "Host": "127.0.0.1:9999",
                        "Origin": "http://127.0.0.1:9999",
                        td_identify_server.CSRF_HEADER: "tok",
                    },
                    json.dumps({"album": str(album), "mbid": _MBID}).encode(),
                )
            self.assertEqual(resp.status, HTTPStatus.BAD_REQUEST)

    def test_rules_server_has_op_lock_and_guarded_activity_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = Path(tmp) / "rules.toml"
            app = td_rules_server.RulesEditorApp(
                rules_path=rules_path,
                environ={},
                token="tok",
                host="127.0.0.1:9999",
            )
            self.assertIsInstance(app._op_lock, type(threading.Lock()))
            # Concurrent save serializes under _op_lock.
            entered = threading.Event()
            release = threading.Event()
            active = False
            overlap = False

            real_save = td_rules_server.td_rules_codec.save_rules_text

            def slow_save(path: Path, text: str) -> tuple[object, object]:
                nonlocal active, overlap
                if active:
                    overlap = True
                active = True
                entered.set()
                try:
                    release.wait(timeout=2.0)
                    return real_save(path, text)
                finally:
                    active = False

            headers = {
                "Host": "127.0.0.1:9999",
                "Origin": "http://127.0.0.1:9999",
                td_rules_server.CSRF_HEADER: "tok",
            }
            body = json.dumps({"mode": "raw", "toml": "schema = 1\n"}).encode()
            with mock.patch.object(
                td_rules_server.td_rules_codec, "save_rules_text", side_effect=slow_save
            ):
                t1 = threading.Thread(
                    target=app.handle_post, args=("/api/save", headers, body)
                )
                t1.start()
                self.assertTrue(entered.wait(timeout=2.0))
                t2 = threading.Thread(
                    target=app.handle_post, args=("/api/save", headers, body)
                )
                t2.start()
                release.set()
                t1.join(timeout=5.0)
                t2.join(timeout=5.0)
            self.assertFalse(overlap)

    def test_rules_page_starts_buttons_disabled_has_busy_guard_and_genre_map_guard(
        self,
    ) -> None:
        html_doc = td_rules_page.render_editor_html("tok", nonce="n")
        self.assertIn('id="btn-validate" class="secondary" disabled', html_doc)
        self.assertIn('id="btn-save" class="primary" disabled', html_doc)
        self.assertIn("let busy = false;", html_doc)
        self.assertIn("genreMapRawOnly", html_doc)

    def test_discover_sibling_script_stops_at_git_boundary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Outer decoy above .git boundary.
            outer = root / "tag_refresh"
            outer.mkdir()
            (outer / "tag_refresh.py").write_text("", encoding="utf-8", newline="\n")
            repo = root / "repo"
            (repo / ".git").mkdir(parents=True)
            nested = repo / "projects" / "tagsmith" / "dock"
            nested.mkdir(parents=True)
            self.assertIsNone(td_tag_refresh._discover_sibling_script(nested))

    def test_sources_codec_matches_quoted_key_and_ignores_bracket_in_multiline(
        self,
    ) -> None:
        existing = (
            'contact = """\n'
            "[not_a_table]\n"
            '"""\n'
            '"acoustid_api_key" = "old"\n'
            "[discogs]\n"
            "enabled = true\n"
        )
        updated = td_sources_codec._upsert_top_level_key(
            existing, 'acoustid_api_key = "new"'
        )
        self.assertNotIn('"old"', updated)
        self.assertEqual(updated.count("acoustid_api_key"), 1)
        self.assertLess(
            updated.index('acoustid_api_key = "new"'), updated.index("[discogs]")
        )

        # Single-quoted key and multiline single-quoted string containing """ inside.
        existing2 = (
            "contact = '''\n"
            '[still_not_a_table] """ignored"""\n'
            "'''\n"
            "'acoustid_api_key' = 'old2'\n"
            "[apple]\n"
            "enabled = true\n"
        )
        updated2 = td_sources_codec._upsert_top_level_key(
            existing2, 'acoustid_api_key = "new2"'
        )
        self.assertNotIn("old2", updated2)
        self.assertEqual(updated2.count("acoustid_api_key"), 1)

    def test_sources_codec_respects_backslash_escape_in_basic_multiline(self) -> None:
        existing = (
            'contact = """\n'
            'escaped \\""" still inside\n'
            "[still_not_a_table]\n"
            '"""\n'
            "[discogs]\n"
            "enabled = true\n"
        )
        updated = td_sources_codec._upsert_top_level_key(
            existing, 'acoustid_api_key = "new3"'
        )
        self.assertEqual(updated.count("acoustid_api_key"), 1)
        self.assertGreater(
            updated.index('acoustid_api_key = "new3"'),
            updated.index("[still_not_a_table]"),
        )
        self.assertLess(
            updated.index('acoustid_api_key = "new3"'),
            updated.index("[discogs]"),
        )

        # An escaped backslash immediately before closing """ must still close the string.
        trailing = 'contact = """\ntrailing \\\\"""\n[discogs]\nenabled = true\n'
        updated_trailing = td_sources_codec._upsert_top_level_key(
            trailing, 'acoustid_api_key = "new4"'
        )
        self.assertEqual(updated_trailing.count("acoustid_api_key"), 1)
        self.assertLess(
            updated_trailing.index('acoustid_api_key = "new4"'),
            updated_trailing.index("[discogs]"),
        )

    def test_activity_and_deadline_are_lock_guarded_properties(self) -> None:
        self.assertIsInstance(
            td_identify_server.IdentifyReviewApp.last_activity, property
        )
        self.assertIsInstance(
            td_identify_server.IdentifyReviewApp.close_deadline, property
        )
        self.assertIsInstance(td_rules_server.RulesEditorApp.last_activity, property)
        self.assertIsInstance(td_rules_server.RulesEditorApp.close_deadline, property)
        with tempfile.TemporaryDirectory() as tmp:
            app = td_rules_server.RulesEditorApp(
                rules_path=Path(tmp) / "rules.toml",
                environ={},
                token="tok",
                host="127.0.0.1:9999",
            )
            app.last_activity = 42.0
            app.close_deadline = 50.0
            self.assertEqual(app.last_activity, 42.0)
            self.assertEqual(app.close_deadline, 50.0)
            app._record_activity(60.0, grace_s=5.0)
            self.assertEqual(app.close_deadline, 65.0)
            app._record_activity(70.0, clear_deadline=False)
            self.assertEqual(app.close_deadline, 65.0)
            app._record_activity(80.0)
            self.assertIsNone(app.close_deadline)


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
