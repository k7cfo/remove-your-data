# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Regressions for verified findings from the Grok Build code review. Synthetic data only."""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

import test_ryd as support

sys.path.insert(0, str(support.REPO / "scripts"))
import ryd_reply  # noqa: E402
import ryd_report  # noqa: E402

ryd = support.ryd


class RegulatorEffectiveDateTests(unittest.TestCase):
    def test_regulator_letter_omits_statute_before_effective_date(self) -> None:
        # Indiana (IN) and Kentucky (KY) consumer laws took effect 2026-01-01.
        for code, law_frag in (("IN", "Indiana"), ("KY", "Kentucky")):
            with self.subTest(region=code):
                pre = ryd_reply.render_draft(
                    "regulator",
                    {
                        "broker": "Example Broker",
                        "name": "Demo Person",
                        "received_on": "2025-12-01",
                        "country": "US",
                        "region": code,
                        "inbox": "demo@example.test",
                    },
                    "overdue",
                    date(2026, 2, 1),
                )
                self.assertNotIn(f"{law_frag} resident:", pre)

                post = ryd_reply.render_draft(
                    "regulator",
                    {
                        "broker": "Example Broker",
                        "name": "Demo Person",
                        "received_on": "2026-01-15",
                        "country": "US",
                        "region": code,
                        "inbox": "demo@example.test",
                    },
                    "overdue",
                    date(2026, 3, 15),
                )
                self.assertIn(f"{law_frag} resident:", post)


class PersonTimezoneTests(support.WorkspaceCase):
    def test_person_today_uses_stored_non_utc_iana_zone(self) -> None:
        east = ryd_reply.person_today("Pacific/Kiritimati")
        west = ryd_reply.person_today("Pacific/Pago_Pago")
        self.assertGreater(east, west)

        with self.connect() as con:
            p_east = support.add_primary(con, name="East Primary")
            ryd.update_person(con, p_east, timezone_name="Pacific/Kiritimati")
            p_west = ryd.add_family_member(
                con,
                {
                    "legal_name": "West Parent",
                    "relationship": "parent",
                    "consent_basis": "authorized_agent",
                    "residency_country": "US",
                    "residency_region": "CA",
                    "timezone": "Pacific/Pago_Pago",
                },
            )
            ryd.add_identifier(con, p_west, "email", "west@example.test")
            con.commit()

            q_east = ryd_reply.build_queue(con, person_id=p_east)
            q_west = ryd_reply.build_queue(con, person_id=p_west)
            self.assertEqual(q_east["as_of"], east.isoformat())
            self.assertEqual(q_west["as_of"], west.isoformat())

            rep_east = ryd.load_report(con, p_east)
            rep_west = ryd.load_report(con, p_west)
            self.assertEqual(rep_east["queue"]["as_of"], east.isoformat())
            self.assertEqual(rep_west["queue"]["as_of"], west.isoformat())

    def test_action_log_writes_local_timestamp_in_person_timezone(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con, name="Pacific Person")
            ryd.update_person(con, pid, timezone_name="America/Los_Angeles")
            bid = ryd.broker_id_for(con, "Example Broker")
            ryd_reply.open_filed(
                con,
                person_id=pid,
                broker_id=bid,
                received_on="2026-01-05",
                today=date(2026, 1, 6),
            )
            row = con.execute(
                "SELECT occurred_at_utc, occurred_at_local FROM action_log ORDER BY id DESC LIMIT 1"
            ).fetchone()
            self.assertTrue(row["occurred_at_utc"].endswith("Z"))
            self.assertIn("-08:00", row["occurred_at_local"])
            self.assertNotEqual(row["occurred_at_utc"], row["occurred_at_local"])


class KeepHostRedactionTests(support.WorkspaceCase):
    def test_keep_host_is_scrubbed_from_cards_and_recap(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con, name="Alex Rivera")
            ryd.add_identifier(con, pid, "keep_host", "https://www.rivera-family.example/bio")
            bid = ryd.broker_id_for(con, "Mirror rivera-family.example Listing")
            ryd.add_listing(con, pid, "Mirror rivera-family.example Listing", "https://mirror.example/1")
            con.execute(
                "INSERT INTO action_log (person_id, broker_id, actor, action, occurred_at_utc, occurred_at_local) "
                "VALUES (?, ?, 'agent', 'checked rivera-family.example', '2026-10-05T12:00:00Z', '2026-10-05T12:00:00Z')",
                (pid, bid),
            )
            con.commit()
            report = ryd.load_report(con, pid)
        now = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)
        m = ryd_report.card_model(report, now=now)
        for out in (
            ryd_report.render_md(m),
            ryd_report.render_text(m),
            ryd_report.render_json(m),
            ryd_report.render_recap(report, m, now=now),
        ):
            self.assertNotIn("rivera-family.example", out)


class RosterIntakeAndAllowlistUiTests(support.WorkspaceCase):
    def test_consented_family_member_without_email_shows_not_searched_callout(self) -> None:
        with self.connect() as con:
            support.add_primary(con, name="Primary Person")
            spouse = ryd.add_family_member(
                con,
                {"legal_name": "Sam Spouse", "relationship": "spouse", "consent_basis": "authorized_agent"},
            )
            con.commit()
            html_before = ryd.render_roster(ryd.load_report(con, spouse))
            self.assertIn("Not searched yet.", html_before)
            self.assertIn("own email", html_before)

            # Adding family with inline email completes intake atomically.
            dest = ryd.apply_roster_post(
                con,
                {
                    "action": "add_person",
                    "legal_name": "Pat Partner",
                    "relationship": "partner",
                    "consent_basis": "authorized_agent",
                    "email": "pat@example.test",
                },
            )
            partner_id = int(dest.split("?p=")[1])
            html_after = ryd.render_roster(ryd.load_report(con, partner_id))
            self.assertNotIn("Not searched yet.", html_after)

            # Invalid inline email rolls back the person row cleanly.
            before_count = con.execute("SELECT COUNT(*) FROM person").fetchone()[0]
            with self.assertRaisesRegex(ValueError, "email"):
                ryd.apply_roster_post(
                    con,
                    {
                        "action": "add_person",
                        "legal_name": "Bad Email",
                        "relationship": "spouse",
                        "consent_basis": "authorized_agent",
                        "email": "not-an-email",
                    },
                )
            after_count = con.execute("SELECT COUNT(*) FROM person").fetchone()[0]
            self.assertEqual(before_count, after_count)

    def test_empty_roster_has_plain_english_and_default_add_consent_is_valid(self) -> None:
        with self.connect() as con:
            empty_html = ryd.render_roster(ryd.load_report(con, None))
            self.assertIn("Add a primary person first", empty_html)
            self.assertNotIn("SKILL.md section 1", empty_html)

            pid = support.add_primary(con, name="Primary Person")
            html = ryd.render_roster(ryd.load_report(con, pid))
            self.assertIn('<option value="unconfirmed" selected>', html)
            self.assertIn('name="email"', html)

    def test_allowlist_rows_never_show_toggle_scan_or_leak_into_header(self) -> None:
        with self.connect() as con:
            ryd.seed_demo(con)
            con.commit()
            pid = 1
            html = ryd.render_roster(ryd.load_report(con, pid))
            self.assertIn("allowlist · never searched", html)
            self.assertNotIn("paused: linkedin.com", html)
            self.assertNotIn("scanning: linkedin.com", html)

            kh_id = con.execute(
                "SELECT id FROM identifier WHERE person_id = ? AND kind = 'keep_host'", (pid,)
            ).fetchone()[0]
            with self.assertRaisesRegex(ValueError, "Allowlist"):
                ryd.apply_roster_post(con, {"action": "toggle_scan", "ident_id": str(kh_id)})

            # Even if flipped directly in SQLite, ident_line must never show keep_* kinds.
            con.execute("UPDATE identifier SET scan = 1 WHERE id = ?", (kh_id,))
            self.assertNotIn("linkedin.com", ryd.ident_line(ryd.list_idents(con, pid)))

            # toggle_scan and delete_ident clear sample flag.
            alias_id = con.execute(
                "SELECT id FROM identifier WHERE person_id = ? AND kind = 'alias'", (pid,)
            ).fetchone()[0]
            ryd.apply_roster_post(con, {"action": "toggle_scan", "ident_id": str(alias_id)})
            self.assertIsNone(
                con.execute("SELECT value FROM config WHERE key = 'sample'").fetchone()
            )


if __name__ == "__main__":
    unittest.main()
