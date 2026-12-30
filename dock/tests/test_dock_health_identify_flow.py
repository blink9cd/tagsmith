"""Tests for dock compound flows, scan, dispatch, and rules-editor behavior."""

from __future__ import annotations

import contextlib
import inspect
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from http import HTTPStatus
from pathlib import Path
from unittest import mock

_HERE = Path(__file__).resolve().parent
_DOCK_DIR = _HERE.parent
_SRC_DIR = _DOCK_DIR / "src"
for _entry in (str(_HERE), str(_SRC_DIR)):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

import dock_case  # noqa: E402, F401 - puts dock, dock_kit, and tools on sys.path
import atomic_write  # noqa: E402 - on sys.path through dock_case
from bounded_run import run_bounded  # noqa: E402 - on sys.path through dock_case
import ta_find  # noqa: E402 - on sys.path through dock_case
import ta_report  # noqa: E402 - on sys.path through dock_case
import td_compound  # noqa: E402 - dock/src inserted above
import td_dispatch  # noqa: E402 - dock/src inserted above
import td_rules_page  # noqa: E402 - dock/src inserted above
import td_rules_server  # noqa: E402 - dock/src inserted above
import td_scan  # noqa: E402 - dock/src inserted above

_MANIFEST_PATH = _DOCK_DIR / "tagsmith.dock.json"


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


class FindCoverNothingFoundTest(unittest.TestCase):
    """``run_find_cover`` must count ``ta_find.FindOutcome.NOTHING_FOUND`` as ``not found 1``."""

    def test_real_ta_report_nothing_found_counts_as_not_found(self) -> None:
        report = ta_find.FindReport(
            album=Path("/Music/Artist/Album"),
            outcome=ta_find.FindOutcome.NOTHING_FOUND,
            proposal=None,
            notes=(),
        )
        raw_json = ta_report.format_find(report, json_out=True)
        out = io.StringIO()
        code = td_compound.run_find_cover(
            Path("/Music/Artist/Album"),
            script=td_dispatch.TAGSMITH_SCRIPT,
            python="py",
            capture_runner=lambda _argv: (0, raw_json),
            undo_suffix_fn=lambda _p: (("undo tags", 0), ("undo art", 0)),
            out=out,
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            out.getvalue().strip(),
            "proposed 0 · proposed big 0 · not found 1 · undo tags 0 · undo art 0",
        )


class RulesPageGenresAndMapTest(unittest.TestCase):
    """Canonical genres preserve commas; ``parseGenreMap`` guards ``__proto__`` and duplicates."""

    def test_canonical_genres_label_and_no_comma_split(self) -> None:
        rendered = td_rules_page.render_editor_html("tok", nonce="n1")
        self.assertIn("Canonical genres (one per line)", rendered)
        self.assertNotIn("comma- or line-separated", rendered)
        self.assertNotIn("[\\r\\n,]+", rendered)

    def test_embedded_js_canonical_commas_proto_and_duplicate_keys(self) -> None:
        node = shutil.which("node")
        if node is None:  # pragma: no cover - node is installed in dev/CI
            self.skipTest("node not installed")
        js = td_rules_page._PAGE_JS
        harness = """
const vm = require("vm");
const fs = require("fs");
const js = fs.readFileSync(process.argv[1], "utf8");
const inputs = new Map();
function makeEl(id, val = "") {
  const el = {
    id, value: val, checked: false, textContent: "", className: "",
    innerHTML: "", dataset: {},
    listeners: {},
    addEventListener(ev, fn) { this.listeners[ev] = fn; },
    appendChild() {},
    setAttribute() {},
    classList: { toggle() {} },
    querySelector() { return { value: "" }; },
  };
  inputs.set(id, el);
  return el;
}
[
  "fields-keep", "fields-remove", "remove-if-rows", "char-preset",
  "char-kinds", "char-keep-values", "con-rename", "consistency-checks",
  "cap-exceptions", "art-min-px", "art-ask-ratio", "art-max-px",
  "art-max-bytes", "art-sidecar", "health-gain-db", "health-min-kbps",
  "health-cutoff-hz", "genres-canonical", "genres-map", "raw-toml",
  "rules-path", "status", "btn-add-rif", "btn-validate", "btn-save", "btn-close",
  "char-compatibility", "char-curly_quotes", "char-dashes_ellipsis",
  "char-invisible", "char-accents",
  "con-whitespace", "con-featuring", "con-artist_album_artist",
  "con-track_numbers", "con-disc_numbers", "con-numbering",
  "con-one_album_one_value", "con-compilation", "con-sort_fields",
  "con-filenames", "con-tag_versions", "con-capitalization"
].forEach(id => makeEl(id));
inputs.get("art-min-px").value = "500";
inputs.get("art-ask-ratio").value = "0.05";
inputs.get("art-max-px").value = "2000";
inputs.get("art-max-bytes").value = "2000000";
inputs.get("art-sidecar").value = "folder";
inputs.get("health-gain-db").value = "99";
inputs.get("health-min-kbps").value = "256";
inputs.get("health-cutoff-hz").value = "16500";
const posted = [];
const formPanel = makeEl("panel-genres");
const sandbox = {
  document: {
    getElementById: id => inputs.get(id) || makeEl(id),
    querySelector: sel => sel.includes("tagsmith-token") ? { content: "t" } : null,
    querySelectorAll: sel => sel === ".panel:not(#panel-raw)" ? [formPanel] : [],
    createElement: () => makeEl("dyn"),
  },
  fetch: async (url, opts) => {
    if (opts && opts.method === "POST") posted.push({ url, body: JSON.parse(opts.body) });
    return { ok: true, status: 200, json: async () => ({ path: "p", tags_digest: "abcdef0123456789", art_digest: "0123456789abcdef", state: { fields: {}, characters: {}, consistency: {}, capitalization: {}, art: { min_px: "500", ask_ratio: "0.05", max_px: "2000", max_bytes: "2000000", sidecar_name: "folder" }, health: { gain_target_db: "99", fake_320_min_kbps: "256", fake_320_cutoff_hz: "16500" }, genres: {} }, toml: "" }) };
  },
  Array, Object, Set, Number, Boolean, String, Error, JSON,
};
vm.runInNewContext(js, sandbox);
(async () => {
  // 1. Canonical genres with commas survive intact, and __proto__ does not pollute Object.prototype.
  inputs.get("genres-canonical").value = "Folk, World, & Country\\nR&B, Soul\\nRock";
  inputs.get("genres-map").value = "__proto__ = Safe\\nAlt Rock = Rock";
  formPanel.listeners.input();
  await inputs.get("btn-validate").listeners.click();
  if (Object.prototype.polluted !== undefined || ({}).toString === undefined) {
    throw new Error("prototype polluted");
  }
  const state = posted[0].body.state;
  const canonical = state.genres.canonical;
  const gmap = state.genres.map;
  // 2. Duplicate left-hand key is rejected cleanly via #status without posting.
  inputs.get("genres-map").value = "Rock = Alternative\\nRock = Indie";
  formPanel.listeners.input();
  const before = posted.length;
  await inputs.get("btn-validate").listeners.click();
  const dupStatus = inputs.get("status").textContent;
  const dupClass = inputs.get("status").className;
  const dupPosted = posted.length !== before;
  console.log(JSON.stringify({ canonical, gmap, dupStatus, dupClass, dupPosted }));
})();
"""
        with tempfile.TemporaryDirectory() as tmp:
            js_file = Path(tmp) / "page.js"
            atomic_write.replace_text(js_file, js)
            proc = run_bounded(
                [node, "-e", harness, str(js_file)],
                timeout=15.0,
            )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        result = json.loads(proc.stdout.strip())
        self.assertEqual(
            result["canonical"],
            ["Folk, World, & Country", "R&B, Soul", "Rock"],
        )
        self.assertEqual(result["gmap"]["__proto__"], "Safe")
        self.assertEqual(result["gmap"]["Alt Rock"], "Rock")
        self.assertFalse(result["dupPosted"])
        self.assertEqual(result["dupClass"], "err")
        self.assertIn("Rock", result["dupStatus"])


class NonAsciiCsrfTokenTest(unittest.TestCase):
    """Non-ASCII ``X-Tagsmith-Token`` headers must return HTTP 403, not raise ``TypeError``."""

    def test_non_ascii_csrf_header_returns_403(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = Path(tmp) / "rules.toml"
            app = td_rules_server.RulesEditorApp(
                rules_path,
                {"XDG_CONFIG_HOME": tmp},
                "tok-ascii",
                host="127.0.0.1:43210",
            )
            resp = app.handle_post(
                "/api/validate",
                {
                    "Host": "127.0.0.1:43210",
                    "Origin": "http://127.0.0.1:43210",
                    "X-Tagsmith-Token": "caf\u00e9-\U0001f3b5",
                },
                b"{}",
            )
            self.assertEqual(resp.status, HTTPStatus.FORBIDDEN)
            self.assertFalse(json.loads(resp.body)["ok"])


class CaptureArgvKeyboardInterruptTest(unittest.TestCase):
    """``capture_argv`` must send SIGINT to the child process group and reap on Stop."""

    def test_keyboard_interrupt_interrupts_process_group_and_reaps_child(self) -> None:
        fake_proc = mock.MagicMock()
        fake_proc.pid = 4242
        fake_proc.communicate.side_effect = [KeyboardInterrupt(), ("", None)]
        with (
            mock.patch.object(td_compound.subprocess, "Popen", return_value=fake_proc),
            mock.patch.object(td_compound.os, "killpg") as mock_killpg,
            self.assertRaises(KeyboardInterrupt),
        ):
            td_compound.capture_argv(["py", "-c", "pass"])
        mock_killpg.assert_called_once_with(4242, td_compound.signal.SIGINT)
        fake_proc.kill.assert_not_called()
        self.assertEqual(fake_proc.communicate.call_count, 2)

    def test_keyboard_interrupt_handles_gone_group_and_kills_stubborn_child(
        self,
    ) -> None:
        fake_proc = mock.MagicMock()
        fake_proc.pid = 4343
        fake_proc.communicate.side_effect = [
            KeyboardInterrupt(),
            subprocess.TimeoutExpired(cmd=["py"], timeout=5.0),
            ("", None),
        ]
        with (
            mock.patch.object(td_compound.subprocess, "Popen", return_value=fake_proc),
            mock.patch.object(
                td_compound.os,
                "killpg",
                side_effect=[ProcessLookupError(), ProcessLookupError()],
            ) as mock_killpg,
            self.assertRaises(KeyboardInterrupt),
        ):
            td_compound.capture_argv(["py", "-c", "pass"])
        self.assertEqual(mock_killpg.call_count, 2)
        self.assertEqual(
            mock_killpg.call_args_list[0].args, (4343, td_compound.signal.SIGINT)
        )
        self.assertEqual(
            mock_killpg.call_args_list[1].args,
            (4343, getattr(td_compound.signal, "SIGKILL", 9)),
        )
        self.assertEqual(fake_proc.communicate.call_count, 3)

    def test_keyboard_interrupt_swallows_post_kill_reap_timeout(self) -> None:
        events: list[tuple[object, ...]] = []
        fake_proc = mock.MagicMock()
        fake_proc.pid = 4545
        outcomes: list[BaseException] = [
            KeyboardInterrupt(),
            subprocess.TimeoutExpired(cmd=["py"], timeout=td_compound.STOP_GRACE_60_S),
            subprocess.TimeoutExpired(cmd=["py"], timeout=td_compound._KILL_WAIT_S),
        ]

        def fake_communicate(*, timeout: float | None = None) -> tuple[str, None]:
            events.append(("communicate", timeout))
            raise outcomes.pop(0)

        def fake_interrupt(pid: int, fallback: object) -> None:
            events.append(("interrupt", pid, fallback))

        def fake_kill(pid: int, fallback: object) -> None:
            events.append(("kill", pid, fallback))

        fake_proc.communicate.side_effect = fake_communicate
        with (
            mock.patch.object(td_compound.subprocess, "Popen", return_value=fake_proc),
            mock.patch.object(
                td_compound, "interrupt_process_group", side_effect=fake_interrupt
            ),
            mock.patch.object(td_compound, "kill_process_group", side_effect=fake_kill),
            self.assertRaises(KeyboardInterrupt),
        ):
            td_compound.capture_argv(["py", "-c", "pass"])
        self.assertEqual(
            events,
            [
                ("communicate", td_compound.ITEM_TIMEOUT_S),
                ("interrupt", 4545, fake_proc.terminate),
                ("communicate", td_compound.STOP_GRACE_60_S),
                ("kill", 4545, fake_proc.kill),
                ("communicate", td_compound._KILL_WAIT_S),
            ],
        )


class CaptureArgvTimeoutTest(unittest.TestCase):
    """``capture_argv`` must return 124 even if post-kill reaping also times out."""

    def test_timeout_swallows_post_kill_reap_timeout(self) -> None:
        events: list[tuple[object, ...]] = []
        fake_proc = mock.MagicMock()
        fake_proc.pid = 4444

        def fake_communicate(*, timeout: float | None = None) -> tuple[str, None]:
            events.append(("communicate", timeout))
            raise subprocess.TimeoutExpired(cmd=["py"], timeout=timeout or 0.0)

        def fake_kill(pid: int, fallback: object) -> None:
            events.append(("kill", pid, fallback))

        fake_proc.communicate.side_effect = fake_communicate
        with (
            mock.patch.object(td_compound.subprocess, "Popen", return_value=fake_proc),
            mock.patch.object(td_compound, "kill_process_group", side_effect=fake_kill),
        ):
            result = td_compound.capture_argv(["py", "-c", "pass"], timeout_s=1.0)
        self.assertEqual(result, (124, ""))
        self.assertEqual(
            events,
            [
                ("communicate", 1.0),
                ("kill", 4444, fake_proc.kill),
                ("communicate", td_compound._KILL_WAIT_S),
            ],
        )


class SymlinkLoopResolutionTest(unittest.TestCase):
    """``relative_track_path`` must refuse symlink loops (``RuntimeError`` / ``OSError``) cleanly."""

    def test_symlink_loop_raises_value_error_and_dispatch_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            album = root / "Album"
            album.mkdir()
            loop_a = album / "a.mp3"
            loop_b = album / "b.mp3"
            _symlink_or_skip(self, loop_a, loop_b)
            _symlink_or_skip(self, loop_b, loop_a)

            # Verify both RuntimeError (Python 3.12 symlink loop) and OSError are refused cleanly.
            for exc in (RuntimeError("Symlink loop"), OSError("ELOOP")):
                with (
                    mock.patch.object(Path, "resolve", side_effect=exc),
                    self.assertRaises(ValueError),
                ):
                    td_scan.relative_track_path(album, loop_a)

            err = io.StringIO()
            with (
                mock.patch.object(
                    Path, "resolve", side_effect=RuntimeError("Symlink loop")
                ),
                contextlib.redirect_stderr(err),
            ):
                code = td_dispatch.main(
                    [
                        "--dispatch",
                        "use-track-cover",
                        "--item",
                        str(album),
                        "--file",
                        str(loop_a),
                    ]
                )
            self.assertEqual(code, 2)
            self.assertIn("error:", err.getvalue())


class TimeoutBudgetAlignmentTest(unittest.TestCase):
    """Internal per-step timeouts must sit strictly below ``tagsmith.dock.json`` budgets."""

    def test_internal_timeouts_are_strictly_below_manifest_budgets(self) -> None:
        manifest = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
        actions = manifest["actions"]

        editor_default = (
            inspect.signature(td_rules_server.run_rules_editor)
            .parameters["timeout_s"]
            .default
        )
        self.assertLess(editor_default, actions["edit-rules"]["timeout_seconds"])

        self.assertLess(
            2 * td_compound.ITEM_TIMEOUT_S,
            actions["scan-album"]["timeout_seconds"],
        )
        for action_name in ("prune-backups", "clear-backups"):
            self.assertLess(
                3 * td_compound.ITEM_TIMEOUT_S,
                actions[action_name]["timeout_seconds"],
                msg=f"3-step {action_name} exceeds manifest timeout",
            )

        self.assertLess(
            td_compound.FIND_COVER_TIMEOUT_S,
            actions["find-cover"]["timeout_seconds"],
        )
        self.assertLess(
            3 * td_compound.LIBRARY_TIMEOUT_S,
            actions["clear-library-backups"]["timeout_seconds"],
        )
        import td_tag_refresh

        self.assertLess(
            td_dispatch._ITEM_TIMEOUT_S + td_tag_refresh.TAG_REFRESH_TIMEOUT_S,
            600.0,
        )


class EditRulesEnvironForwardingTest(unittest.TestCase):
    """``_dispatch_global`` must pass injected ``environ`` through to ``editor_fn``."""

    def test_edit_rules_forwards_injected_environ(self) -> None:
        seen_env: list[object] = []

        def fake_editor(
            *, rules_path: Path | None = None, environ: object = None
        ) -> int:
            seen_env.append((rules_path, environ))
            return 0

        injected = {"XDG_CONFIG_HOME": "/tmp/custom-xdg"}
        code = td_dispatch.main(
            ["--dispatch", "edit-rules"],
            editor_fn=fake_editor,
            environ=injected,
        )
        self.assertEqual(code, 0)
        self.assertEqual(seen_env, [(None, injected)])


if __name__ == "__main__":  # pragma: no cover - direct-run entry point
    unittest.main()
