# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import ryd  # noqa: E402
import ryd_report as rr  # noqa: E402
import test_ryd as support  # noqa: E402


class ReportNumbersTests(support.WorkspaceCase):
    def setUp(self) -> None:
        super().setUp()
        self.now = datetime.now(timezone.utc)
        with self.connect() as con:
            self.pid = support.add_primary(con)
            con.execute("INSERT INTO broker (name, channel) VALUES ('Acme', 'form')")
            self.bid = con.execute("SELECT id FROM broker WHERE name='Acme'").fetchone()[0]
            con.execute(
                "INSERT INTO listing (person_id, broker_id, url, found_via, pii_shown, status,"
                " created_at_utc, updated_at_utc) VALUES (?, ?, 'https://x.example/a', 'm', 'name', 'filed', ?, ?)",
                (self.pid, self.bid, ryd.utc_iso(), ryd.utc_iso()),
            )
            self.lid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
            con.commit()

    def clock(self, con, due: str, status: str = "open", broker=None, listing=None) -> None:
        con.execute(
            "INSERT INTO clock (person_id, listing_id, broker_id, kind, legal_basis,"
            " started_at_utc, due_at_utc, status) VALUES (?, ?, ?, 'verify_email', 'tos', ?, ?, ?)",
            (self.pid, listing, broker, ryd.utc_iso(), due, status),
        )
        con.commit()

    def report(self):
        with self.connect() as con:
            return ryd.load_report(con, None)

    def test_unhandled_mail_is_not_capped_at_display_limit(self) -> None:
        with self.connect() as con:
            for i in range(60):
                con.execute(
                    "INSERT INTO email_event (person_id, mailbox, from_domain, subject,"
                    " received_at_utc, had_code_or_link, handled) VALUES (?, 'm@example.com',"
                    " 'x.example', 's', ?, 0, 0)",
                    (self.pid, ryd.utc_iso(self.now - timedelta(minutes=i))),
                )
            con.commit()
        report = self.report()
        self.assertEqual(report["unhandled_mail"], 60)
        self.assertEqual(len(report["emails"]), 50)
        m = rr.card_model(report)
        self.assertIn("UNHANDLED MAIL EVENTS: 60", rr.render_recap(report, m))

    def test_recap_honours_person_values_and_paused_words(self) -> None:
        with self.connect() as con:
            con.execute("UPDATE person SET cadence_hours = 24, anonymity_mode = 'max' WHERE id = ?", (self.pid,))
            con.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('paused', 'true')")
            con.commit()
        report = self.report()
        text = rr.render_recap(report, rr.card_model(report))
        self.assertIn("paused: yes", text)
        self.assertIn("cadence: 24h | anonymity: max", text)
        self.assertTrue(ryd.is_paused({"paused": "Yes"}))
        self.assertFalse(ryd.is_paused({"paused": "0"}))

    def test_clock_with_only_listing_keeps_broker(self) -> None:
        with self.connect() as con:
            self.clock(con, ryd.utc_iso(self.now + timedelta(days=2)), listing=self.lid)
        clocks = self.report()["open_clocks"]
        self.assertEqual(clocks[0]["broker"], "Acme")

    def test_overdue_status_with_future_due_is_not_listed_twice(self) -> None:
        with self.connect() as con:
            self.clock(con, ryd.utc_iso(self.now + timedelta(days=3)), status="overdue", broker=self.bid)
        report = self.report()
        text = rr.render_recap(report, rr.card_model(report, now=self.now), now=self.now)
        self.assertEqual(text.count("clock#"), 1)
        self.assertEqual(report["overdue"], [])

    def test_overdue_status_with_unparseable_due_is_still_listed(self) -> None:
        with self.connect() as con:
            self.clock(con, "not-a-date", status="overdue", broker=self.bid)
        report = self.report()
        self.assertEqual(len(report["overdue"]), 1)

    def test_extreme_dates_do_not_crash(self) -> None:
        self.assertIsNone(ryd.parse_utc("0001-01-01T00:00:00+05:00"))
        self.assertIsNone(rr._parse("0001-01-01T00:00:00+05:00"))
        with self.connect() as con:
            self.clock(con, "0001-01-01T00:00:00+05:00", broker=self.bid)
        report = self.report()
        rr.render_recap(report, rr.card_model(report))
        self.assertIn("<html", ryd.render_html(report, live=True).lower())

    def test_report_parser_matches_core_parser(self) -> None:
        for raw in (" 2026-01-02T03:04:05z ", "2026-01-02T03:04:05Z", "2026-01-02T03:04:05"):
            self.assertIsNotNone(rr._parse(raw))
            self.assertEqual(rr._parse(raw), ryd.parse_utc(raw))

    def test_bad_refresh_seconds_coerced(self) -> None:
        for bad in ("abc", "1.5", "45", "-1"):
            with self.connect() as con:
                con.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('refresh_seconds', ?)", (bad,))
                con.commit()
                self.assertEqual(ryd.get_settings(con)["refresh_seconds"], "30")
                report = ryd.load_report(con, None)
            self.assertIn('content="30"', ryd.render_html(report, live=True))

    def test_person_query_bounds(self) -> None:
        self.assertEqual(ryd.person_query({"p": ["3"]}), 3)
        for raw in ("99999999999999999999", "0", "-2", "x"):
            self.assertIsNone(ryd.person_query({"p": [raw]}))


if __name__ == "__main__":
    unittest.main()
