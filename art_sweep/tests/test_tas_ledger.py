"""The art sweep's ledgers sit apart from the tag sweep's and from each other."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(_HERE.parent / "src")]

import tas_ledger  # noqa: E402 - import follows the src sys.path bootstrap
import ts_sweep_ledger  # noqa: E402 - on sys.path through tas_located


class LedgerPathTest(unittest.TestCase):
    def test_three_distinct_ledgers_in_one_state_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {"XDG_STATE_HOME": tmp}
            library = Path(tmp) / "Music"
            tag = ts_sweep_ledger.ledger_path(library, env)
            art_apply = tas_ledger.ledger_path(library, env)
            art_find = tas_ledger.find_ledger_path(library, env)
            self.assertEqual(len({tag, art_apply, art_find}), 3)
            self.assertEqual(art_find.parent, art_apply.parent)
            self.assertEqual(
                art_find.name, art_apply.name.replace(".jsonl", "-find.jsonl")
            )
            self.assertEqual(art_apply.parent.parent.name, "tagsmith-art")


if __name__ == "__main__":
    unittest.main()
