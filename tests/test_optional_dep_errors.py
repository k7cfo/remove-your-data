# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Clean one-line errors for a missing Pillow backend and unreadable law pack files."""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ryd as support  # noqa: E402

ryd = support.ryd


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ryd.main(argv)
    return code, out.getvalue(), err.getvalue()


class PillowBackendTests(support.WorkspaceCase):
    def test_pillow_backend_without_pillow_is_a_clean_error(self) -> None:
        with mock.patch.dict(sys.modules, {"PIL": None}):
            code, _, err = run(["report", "--image", "--backend", "pillow", "--workspace", str(self.workspace)])
        self.assertEqual(code, 1)
        self.assertIn("Pillow is not installed; use --backend stdlib", err)
        self.assertNotIn("Traceback", err)

    def test_stdlib_backend_still_renders(self) -> None:
        code, out, _ = run(["report", "--image", "--backend", "stdlib", "--workspace", str(self.workspace)])
        self.assertEqual(code, 0)
        self.assertTrue(Path(out.strip()).read_bytes().startswith(b"\x89PNG"))


class BadPackFileTests(unittest.TestCase):
    def test_undecodable_and_deeply_nested_packs_are_invalid_not_crashes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-test-") as tmp:
            packs = Path(tmp)
            (packs / "bad-utf8.json").write_bytes(b"\xff\xfe\x00")
            (packs / "deep.json").write_text("[" * 100_000, encoding="utf-8")
            code, _, err = run(["law-validate", "--packs", str(packs)])
        self.assertEqual(code, 1)
        self.assertIn("bad-utf8.json: unreadable", err)
        self.assertIn("deep.json: unreadable", err)

    def test_summary_line_still_printed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-test-") as tmp:
            (Path(tmp) / "x.json").write_bytes(b"\xff")
            _, out, _ = run(["law-validate", "--packs", tmp])
        self.assertRegex(out, r"^0/\d+ packs valid")


@unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can read a chmod 000 file")
class UnreadablePackTests(support.WorkspaceCase):
    def setUp(self) -> None:
        super().setUp()
        self.laws = ryd._laws_module()
        self.packs = Path(self.tmp.name) / "packs"
        self.packs.mkdir()
        shutil.copy(self.laws.PACKS_DIR / "us-co.json", self.packs / "us-co.json")
        self.locked = self.packs / "us-tx.json"
        shutil.copy(self.laws.PACKS_DIR / "us-tx.json", self.locked)
        self.locked.chmod(0)  # the workspace tmp dir is writable, so cleanup still removes it

    def test_load_packs_raises_law_error_for_an_unreadable_file(self) -> None:
        with self.assertRaises(self.laws.LawError) as ctx:
            self.laws.load_packs(self.packs)
        self.assertIn("us-tx.json", str(ctx.exception))
        self.locked.chmod(0o600)
        self.locked.write_text("[]", encoding="utf-8")
        with self.assertRaises(self.laws.LawError):
            self.laws.load_packs(self.packs)

    def test_law_plan_with_a_chmod_000_pack_is_a_clean_error(self) -> None:
        load = self.laws.load_packs
        with mock.patch.object(self.laws, "load_packs", lambda: load(self.packs)):
            code, _, err = run(["law-plan", "--workspace", str(self.workspace), "--person-id", "1"])
        self.assertEqual(code, 1)
        self.assertIn("us-tx.json", err)
        self.assertNotIn("Traceback", err)


if __name__ == "__main__":
    unittest.main()
