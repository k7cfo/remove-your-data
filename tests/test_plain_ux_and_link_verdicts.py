# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Plain-English roster labels, Needs You coaching, FL narrow-law cue, and privacy-safe link verdicts."""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime, timezone

import test_ryd as support

sys.path.insert(0, str(support.REPO / "scripts"))
import ryd_reply  # noqa: E402
import ryd_report  # noqa: E402

ryd = support.ryd


class PlainRosterAndFloridaTagTests(support.WorkspaceCase):
    def test_roster_uses_plain_english_labels_while_preserving_form_values(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con, name="Morgan Example")
            spouse = ryd.add_family_member(
                con,
                {"legal_name": "Taylor Example", "relationship": "spouse", "consent_basis": "authorized_agent"},
            )
            con.commit()
            primary_html = ryd.render_roster(ryd.load_report(con, pid))
            spouse_html = ryd.render_roster(ryd.load_report(con, spouse))

        self.assertIn("This is me", primary_html)
        self.assertIn('value="self"', primary_html)
        self.assertIn("Leave this website up (domain)", primary_html)
        self.assertIn("Leave this page up (exact link)", primary_html)
        self.assertIn("Other names &amp; nicknames", primary_html)
        self.assertIn("<em>You</em>", primary_html)
        self.assertIn("<em>Spouse</em>", primary_html)
        self.assertNotIn("<code>keep_host</code>", primary_html)

        self.assertIn("They asked me to help", spouse_html)
        self.assertIn('value="authorized_agent"', spouse_html)
        self.assertIn("Not yet (do not search)", spouse_html)

    def test_florida_dashboard_shows_narrow_law_tag(self) -> None:
        with self.connect() as con:
            pid = ryd.add_primary_person(con, "Pat Florida", country="US", region="FL")
            ryd.complete_intake(con, pid)
            con.commit()
            html = ryd.render_html(ryd.load_report(con, pid), live=True)
        self.assertIn("FL narrow law · voluntary requests by default", html)


class LinkVerdictAndCoachingTests(support.WorkspaceCase):
    def test_summarize_link_verdict_never_leaks_urls_or_hosts(self) -> None:
        safe = [{"url": "https://broker.example/verify?t=secret", "host": "broker.example", "ok_to_open": True, "reason": "matches broker.example"}]
        bad_host = [{"url": "https://evil-phish.example/click", "host": "evil-phish.example", "ok_to_open": False, "reason": "different host (expected broker.example)"}]
        shortener = [{"url": "https://bit.ly/abc", "host": "bit.ly", "ok_to_open": False, "reason": "URL shortener hides the real host"}]
        http_bad = [{"url": "http://broker.example/v", "host": "broker.example", "ok_to_open": False, "reason": "plaintext http:// link"}]
        no_broker = [{"url": "https://unknown.example/v", "host": "unknown.example", "ok_to_open": False, "reason": "no broker domain on file to compare against"}]

        v_safe = ryd_reply.summarize_link_verdict(safe)
        v_bad = ryd_reply.summarize_link_verdict(bad_host)
        v_short = ryd_reply.summarize_link_verdict(shortener)
        v_http = ryd_reply.summarize_link_verdict(http_bad)
        v_none = ryd_reply.summarize_link_verdict(no_broker)

        self.assertEqual(v_safe, "verified broker link")
        self.assertEqual(v_bad, "do not open link - host does not match broker")
        self.assertEqual(v_short, "do not open link - URL shortener")
        self.assertEqual(v_http, "do not open link - insecure http link")
        self.assertEqual(v_none, "do not open link yet - no broker domain on file")
        for verdict in (v_safe, v_bad, v_short, v_http, v_none):
            self.assertNotIn("http", verdict.replace("insecure http link", ""))
            self.assertNotIn("example", verdict)
            self.assertNotIn("bit.ly", verdict)

    def test_verify_link_verdict_and_official_optout_coaching_on_dashboard_and_recap(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con, name="Jordan Example")
            con.execute(
                "INSERT INTO broker (name, optout_url, channel) VALUES (?, ?, 'form')",
                ("BrokerOne", "https://brokerone.example/optout"),
            )
            bid1 = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
            con.execute(
                "INSERT INTO broker (name, optout_url, channel) VALUES (?, ?, 'form')",
                ("BrokerTwo", "https://brokertwo.example/optout"),
            )
            bid2 = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])

            # Safe broker-domain verify link
            ryd_reply.record_reply(
                con,
                workspace=self.workspace,
                person_id=pid,
                broker_id=bid1,
                text="Please click this confirmation link to verify your opt-out: https://brokerone.example/confirm?token=SECRET_TOKEN_1",
                today=date(2026, 10, 5),
            )
            # Host-mismatch phishing verify link
            ryd_reply.record_reply(
                con,
                workspace=self.workspace,
                person_id=pid,
                broker_id=bid2,
                text="Click here to verify your removal request: https://phish-lookalike.example/steal?token=SECRET_TOKEN_2",
                today=date(2026, 10, 5),
            )
            con.commit()
            report = ryd.load_report(con, pid)

        html = ryd.render_html(report, live=True)
        now = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)
        m = ryd_report.card_model(report, now=now)
        recap = ryd_report.render_recap(report, m, now=now)
        md = ryd_report.render_md(m)

        # Dashboard shows plain-English coaching, official optout_url, and privacy-safe link verdicts.
        self.assertIn("verified broker link", html)
        self.assertIn("do not open link - host does not match broker", html)
        self.assertIn("Open your email inbox and click the broker&#x27;s confirmation link", html)
        self.assertIn("https://brokerone.example/optout", html)
        self.assertIn("Open official opt-out page", html)

        # Email verify links and tokens NEVER leak onto the dashboard, recap, or cards.
        for blob in (html, recap, md):
            self.assertNotIn("SECRET_TOKEN_1", blob)
            self.assertNotIn("SECRET_TOKEN_2", blob)
            self.assertNotIn("phish-lookalike.example", blob)

        # Recap surfaces the privacy-safe verdicts without any URLs.
        self.assertIn("[verified broker link]", recap)
        self.assertIn("[do not open link - host does not match broker]", recap)
        self.assertNotIn("https://", recap)

    def test_migrate_adds_link_verdict_to_legacy_broker_reply_table(self) -> None:
        with self.connect() as con:
            con.execute("DROP TABLE broker_reply")
            con.execute(
                """
                CREATE TABLE broker_reply (
                  id INTEGER PRIMARY KEY,
                  case_id INTEGER NOT NULL REFERENCES broker_case(id),
                  reply_class TEXT NOT NULL,
                  matched_json TEXT NOT NULL,
                  also_json TEXT NOT NULL,
                  evidence_sha256 TEXT NOT NULL,
                  evidence_path TEXT,
                  from_domain TEXT,
                  received_at_utc TEXT NOT NULL,
                  explanation TEXT NOT NULL
                )
                """
            )
            con.commit()
            ryd.migrate(con)
            self.assertIn("link_verdict", ryd.table_cols(con, "broker_reply"))


if __name__ == "__main__":
    unittest.main()
