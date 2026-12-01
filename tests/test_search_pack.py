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

    def test_existing_unreadable_file_counts_the_cap_as_spent(self) -> None:
        warning = "serpapi-usage.json unreadable; assuming the monthly cap is spent (delete it to reset)"
        for text in ("[]", '"x"', '{"month": "2026-11", "used": null}', "not json"):
            with self.subTest(text=text):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    b = self.budget(text)
                self.assertEqual((b.used, b.left), (100, 0))
                self.assertEqual(err.getvalue().strip(), warning)

    def test_missing_file_and_good_file_are_unchanged(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-test-") as tmp:
            self.assertEqual(ryd.SerpBudget(Path(tmp) / "serpapi-usage.json", 100, month="2026-11").left, 100)
        self.assertEqual(self.budget('{"month": "2026-11", "used": 7}').left, 93)
        self.assertEqual(self.budget('{"month": "2026-10", "used": 7}').left, 100)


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


class StoredTimezoneTests(support.WorkspaceCase):
    """A stored zone this host no longer knows (US/Eastern on Debian 13) must not block other saves."""

    LEGACY = "Legacy/Nowhere"  # absent everywhere, so the test does not depend on the host's tz database

    def store_legacy(self) -> None:
        with self.connect() as con:
            con.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('timezone', ?)", (self.LEGACY,))
            con.commit()

    def test_cli_pause_keeps_an_unchanged_legacy_timezone(self) -> None:
        self.store_legacy()
        args = argparse.Namespace(workspace=self.workspace, show=False, cadence=None, anonymity=None,
                                  timezone=None, refresh=None, paused="1", apply_people=False)
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(ryd.cmd_settings(args), 0, err.getvalue())
        with self.connect(readonly=True) as con:
            settings = ryd.get_settings(con)
        self.assertEqual((settings["paused"], settings["timezone"]), ("1", self.LEGACY))

    def test_dashboard_form_with_the_stored_value_saves(self) -> None:
        self.store_legacy()
        with self.connect() as con:
            ryd.apply_settings(con, {"cadence_hours": "24", "anonymity_mode": "dedicated",
                                     "timezone": self.LEGACY, "refresh_seconds": "30", "paused": "on"})
            self.assertEqual(ryd.get_settings(con)["paused"], "1")

    def test_a_changed_unknown_timezone_is_still_rejected(self) -> None:
        self.store_legacy()
        with self.connect() as con:
            with self.assertRaisesRegex(ValueError, "Unknown timezone"):
                ryd.apply_settings(con, {"timezone": "Mars/Phobos"})
            ryd.apply_settings(con, {"timezone": "America/New_York"})
            self.assertEqual(ryd.get_settings(con)["timezone"], "America/New_York")


if __name__ == "__main__":
    unittest.main()
