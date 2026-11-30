# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_ryd as support

ryd = support.ryd


class ScanPackTests(unittest.TestCase):
    def test_double_quotes_do_not_break_the_phrase(self) -> None:
        queries = ryd.scan_pack([{"kind": "name", "value": 'Pat "Q" Test', "scan": 1}])
        self.assertIn('"Pat Q Test"', queries)
        for q in queries:
            self.assertEqual(q.split(" site:")[0].count('"') % 2, 0, q)

    def test_value_that_is_only_quotes_is_skipped(self) -> None:
        self.assertEqual(ryd.scan_pack([{"kind": "alias", "value": '""', "scan": 1}]), [])


class SerpBudgetTests(unittest.TestCase):
    def budget(self, text: str, cap: int = 100) -> "ryd.SerpBudget":
        tmp = tempfile.TemporaryDirectory(prefix="ryd-test-")
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "serpapi-usage.json"
        path.write_text(text)
        return ryd.SerpBudget(path, cap, month="2026-11")

    def test_corrupt_usage_files_never_raise_or_exceed_the_cap(self) -> None:
        # Policy-neutral: whether a corrupt file counts as zero (open) or spent (closed) is decided
        # elsewhere; either way it must not raise and must never grant more than the cap.
        for text in ("[]", '{"month":"2026-11","used":null}', '"x"', "not json"):
            with self.subTest(text=text):
                b = self.budget(text)
                self.assertLessEqual(b.left, 100)
                self.assertGreaterEqual(b.left, 0)

    def test_negative_usage_cannot_exceed_the_cap(self) -> None:
        b = self.budget('{"month":"2026-11","used":-50}')
        self.assertLessEqual(b.left, 100)


class EligibilityTests(support.WorkspaceCase):
    def test_report_pack_is_empty_for_an_unconfirmed_person(self) -> None:
        with self.connect() as con:
            support.add_primary(con)
            kid = ryd.add_family_member(con, {"legal_name": "Kid Unconfirmed", "relationship": "child"})
            self.assertEqual(ryd.load_report(con, kid)["pack"], [])
            primary = ryd.load_report(con, 1)
            self.assertTrue(primary["pack"])

    def serp_check(self, allow_max: bool = False) -> tuple[int, list[str]]:
        args = argparse.Namespace(
            workspace=self.workspace, serpapi=True, allow_max=allow_max, engines=None, person_id=None
        )
        seen: list[str] = []

        def fake(idents, engines, **kw):
            seen.append(idents[0]["value"])
            return []

        env = {"SERPAPI_API_KEY": "k"}
        with mock.patch.dict(os.environ, env), mock.patch.object(ryd, "serpapi_check", fake), \
                mock.patch.object(ryd, "serpapi_account_left", lambda *_a, **_k: None), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = ryd.cmd_serp_check(args)
        return rc, seen

    def test_serp_check_skips_a_person_set_to_max_anonymity(self) -> None:
        with self.connect() as con:
            a = support.add_primary(con, name="Open Person")
            b = support.add_primary(con, name="Private Person")
            con.execute("UPDATE person SET anonymity_mode = 'max' WHERE id = ?", (b,))
        rc, seen = self.serp_check()
        self.assertEqual(rc, 0)
        self.assertEqual(seen, ["Open Person"])
        _, seen = self.serp_check(allow_max=True)
        self.assertEqual(sorted(seen), ["Open Person", "Private Person"])


class TimezoneTests(support.WorkspaceCase):
    def test_unknown_timezone_is_rejected(self) -> None:
        with self.connect() as con:
            with self.assertRaisesRegex(ValueError, "Unknown timezone"):
                ryd.apply_settings(con, {"timezone": "Mars/Phobos"})
            ryd.apply_settings(con, {"timezone": "America/New_York"})
            self.assertEqual(ryd.get_settings(con)["timezone"], "America/New_York")


if __name__ == "__main__":
    unittest.main()
