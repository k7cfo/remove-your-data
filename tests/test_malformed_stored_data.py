# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""One bad stored value must not break the dashboard or the card. Synthetic data only."""
from __future__ import annotations

import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone

import test_ryd as support

sys.path.insert(0, str(support.REPO / "scripts"))
import ryd_reply  # noqa: E402
import ryd_report as rr  # noqa: E402

ryd = support.ryd
UTC = timezone.utc


class MalformedStoredDataTests(support.WorkspaceCase):
    def test_unparseable_listing_url_renders_unlinked(self) -> None:
        self.assertFalse(ryd.safe_http_url("http://[::1"))
        with self.connect() as con:
            ryd.seed_demo(con)
            con.execute("UPDATE listing SET url = 'http://[::1' || id")
            con.commit()
        with self.connect(readonly=True) as con:
            report = ryd.load_report(con, None)
        page = ryd.render_html(report, live=False)
        self.assertIn("http://[::1", page)
        self.assertNotIn('href="http://[::1', page)
        card = rr.card_model(report, now=datetime.now(UTC))
        self.assertTrue(rr.render_recap(report, card))

    def test_empty_cleaned_vendor_is_unknown(self) -> None:
        for name in ("___", "|||"):
            report = {
                "listings": [{"id": 1, "broker": name, "status": "found", "updated_at_utc": ""}],
                "open_clocks": [{"id": 1, "broker": name, "status": "open", "due_at_utc": "2030-01-01T00:00:00Z"}],
                "log": [],
                "counts": {},
            }
            model = rr.card_model(report, now=datetime(2029, 1, 1, tzinfo=UTC))
            self.assertEqual([v["vendor"] for v in model["vendors"]], ["Unknown vendor"], name)
            self.assertEqual(model["vendors"][0]["next_due"], "2030-01-01T00:00:00Z")
            self.assertIn("| Unknown vendor |", rr.render_md(model))


class BlobStoredDataTests(support.WorkspaceCase):
    """SQLite lets any column hold a BLOB; a byte value must render, not raise."""

    def seed(self, sql: str) -> None:
        with self.connect() as con:
            ryd.seed_demo(con)
            con.execute(sql)
            con.commit()

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(support.REPO / "scripts" / "ryd.py"), *args, "--workspace", str(self.workspace)],
            cwd=support.REPO, text=True, capture_output=True, check=False,
        )

    def test_parsers_and_url_check_reject_non_text(self) -> None:
        for value in (b"\x00", b"2025-01-01T00:00:00Z", 20250101, 1.5):
            with self.subTest(value=value):
                self.assertIsNone(ryd.parse_utc(value))
                self.assertIsNone(rr._parse(value))
                self.assertFalse(ryd.safe_http_url(value))
                self.assertIn("<td", ryd.cell(value, url=True))
        self.assertNotIn("href", ryd.cell(b"https://example.invalid/x", url=True))

    def test_blob_due_at_does_not_break_recap_or_any_report_format(self) -> None:
        self.seed("UPDATE clock SET due_at_utc = X'00'")
        for args in (("recap",), ("report",), ("report", "--text"), ("report", "--json"), ("report", "--image"), ("next",)):
            with self.subTest(args=args):
                run = self.cli(*args)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertNotIn("Traceback", run.stderr)

    def test_blob_listing_url_does_not_break_the_dashboard_or_export(self) -> None:
        self.seed("UPDATE listing SET url = X'00' WHERE id = (SELECT MIN(id) FROM listing)")
        with self.connect(readonly=True) as con:
            report = ryd.load_report(con, None)
        for live in (True, False):
            with self.subTest(live=live):
                page = ryd.render_html(report, live=live)
                self.assertIn('class="item-url"', page)
        run = self.cli("export")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.cli("report").returncode, 0)


class TimestampTests(unittest.TestCase):
    def test_parse_forms_agree_on_every_python(self) -> None:
        cases = {
            "2025-01-01T00:00:00.5Z": datetime(2025, 1, 1, 0, 0, 0, 500000, tzinfo=UTC),
            "2025-01-01T00:00:00.12345Z": datetime(2025, 1, 1, 0, 0, 0, 123450, tzinfo=UTC),
            "20250101T000000Z": datetime(2025, 1, 1, tzinfo=UTC),
            "20250101T000000+0000": datetime(2025, 1, 1, tzinfo=UTC),
            "  2025-01-01T00:00:00Z ": datetime(2025, 1, 1, tzinfo=UTC),
        }
        for raw, want in cases.items():
            self.assertEqual(ryd.parse_utc(raw), want, raw)
            self.assertEqual(rr._parse(raw), want, raw)
        self.assertIsNone(ryd.parse_utc("not a date"))
        self.assertIsNone(rr._parse("not a date"))

    def test_numeric_offset_comma_and_basic_date_forms(self) -> None:
        cases = {
            "2025-01-01T00:00:00+0000": datetime(2025, 1, 1, tzinfo=UTC),
            "2025-01-01T00:00:00+00": datetime(2025, 1, 1, tzinfo=UTC),
            "2025-01-01T00:00:00-0500": datetime(2025, 1, 1, tzinfo=timezone(timedelta(hours=-5))),
            "20250101T000000.5Z": datetime(2025, 1, 1, 0, 0, 0, 500000, tzinfo=UTC),
            "20250101T000000,5Z": datetime(2025, 1, 1, 0, 0, 0, 500000, tzinfo=UTC),
            "20250101": datetime(2025, 1, 1, tzinfo=UTC),
        }
        for raw, want in cases.items():
            self.assertEqual(rr._parse(raw), want, raw)
            self.assertEqual(ryd.parse_utc(raw), want, raw)

    def test_utc_iso_converts_offsets(self) -> None:
        five = timezone(timedelta(hours=5))
        stamp = datetime(2025, 1, 1, 12, tzinfo=five)
        self.assertEqual(ryd.utc_iso(stamp), "2025-01-01T07:00:00Z")
        self.assertEqual(ryd_reply.utc_iso(stamp), "2025-01-01T07:00:00Z")
        self.assertEqual(ryd.utc_iso(datetime(2025, 1, 1, 12, tzinfo=UTC)), "2025-01-01T12:00:00Z")


if __name__ == "__main__":
    unittest.main()
