# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""A corrupt SerpApi usage file counts as spent, not as zero. No network."""
from __future__ import annotations

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ryd as support  # noqa: E402

ryd = support.ryd
MONTH = "2026-10"
CAP = 5
WARNING = "serpapi-usage.json unreadable; assuming the monthly cap is spent (delete it to reset)"


class SerpBudgetFailClosedTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "serpapi-usage.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def load(self) -> tuple["ryd.SerpBudget", str]:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            budget = ryd.SerpBudget(self.path, cap=CAP, month=MONTH)
        return budget, err.getvalue()

    def test_every_corrupt_form_counts_as_spent(self) -> None:
        forms = {
            "binary garbage": b"\xff\xfe\x00\x80garbage",
            "not json": b"{oops",
            "overflow float": b'{"month": "2026-10", "used": 1e400}',
            "list": b"[]",
            "null": b"null",
            "string": b'"used"',
            "negative": b'{"month": "2026-10", "used": -100}',
            "string used": b'{"month": "2026-10", "used": "2"}',
            "float used": b'{"month": "2026-10", "used": 1.5}',
            "bool used": b'{"month": "2026-10", "used": true}',
            "null used": b'{"month": "2026-10", "used": null}',
            "missing used": b'{"month": "2026-10"}',
            "empty": b"",
            "empty object": b"{}",
            "month missing": b'{"used": 99}',
            "month null": b'{"month": null, "used": 3}',
            "month list": b'{"month": ["x"], "used": 1}',
            "month not a month": b'{"month": "soon", "used": 1}',
        }
        for name, raw in forms.items():
            with self.subTest(name):
                self.path.write_bytes(raw)
                budget, err = self.load()
                self.assertEqual(budget.used, CAP)
                self.assertEqual(budget.left, 0)
                self.assertEqual(err.strip(), WARNING)

    def test_missing_file_starts_at_zero(self) -> None:
        budget, err = self.load()
        self.assertEqual((budget.used, budget.left, err), (0, CAP, ""))

    def test_other_month_starts_at_zero_without_warning(self) -> None:
        self.path.write_text('{"month": "2026-09", "used": 4}')
        budget, err = self.load()
        self.assertEqual((budget.used, err), (0, ""))

    def test_impossible_month_counts_as_spent(self) -> None:
        for stored in ("2026-13", "2026-00", "0000-10", "2026-1x"):
            with self.subTest(stored):
                self.path.write_text('{"month": "%s", "used": 0}' % stored)
                budget, err = self.load()
                self.assertEqual((budget.used, budget.left), (CAP, 0))
                self.assertEqual(err.strip(), WARNING)

    def test_future_month_counts_as_spent(self) -> None:
        for stored in ("2099-12", "2026-11", "2027-01"):
            with self.subTest(stored):
                self.path.write_text('{"month": "%s", "used": 0}' % stored)
                budget, err = self.load()
                self.assertEqual((budget.used, budget.left), (CAP, 0))
                self.assertEqual(err.strip(), WARNING)

    def test_earlier_months_reset_to_zero(self) -> None:
        for stored in ("2026-09", "2025-12", "1999-01"):
            with self.subTest(stored):
                self.path.write_text('{"month": "%s", "used": 4}' % stored)
                budget, err = self.load()
                self.assertEqual((budget.used, budget.left, err), (0, CAP, ""))

    def test_valid_file_still_counts(self) -> None:
        self.path.write_text('{"month": "2026-10", "used": 2}')
        budget, err = self.load()
        self.assertEqual((budget.used, budget.left, err), (2, CAP - 2, ""))

    def test_load_used_helper(self) -> None:
        self.path.write_text("[]")
        self.assertIsNone(ryd._load_used(self.path, MONTH))
        self.path.write_text('{"month": "2026-10", "used": 3}')
        self.assertEqual(ryd._load_used(self.path, MONTH), 3)


if __name__ == "__main__":
    unittest.main()
