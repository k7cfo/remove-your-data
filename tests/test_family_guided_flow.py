# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Tests for multi-person family/friend flows, minor guardian intake, update-person,
listing status sync on reply, recap timestamps, timezone aliases, and CA-only DROP tag."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ryd as support  # noqa: E402

ryd = support.ryd


class FamilyGuidedFlowTests(support.WorkspaceCase):
    def cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ryd.main([argv[0], "--workspace", str(self.workspace), *argv[1:]])
        return rc, out.getvalue(), err.getvalue()

    def test_minor_without_email_completes_intake_via_guardian_filer(self) -> None:
        self.assertEqual(self.cli("add-primary", "--name", "Linda Miller", "--region", "GA")[0], 0)
        self.assertEqual(self.cli("add-ident", "--person-id", "1", "--kind", "email", "--value", "linda@example.com")[0], 0)
        self.assertEqual(self.cli("intake-complete", "--person-id", "1")[0], 0)

        rc, pid_out, _ = self.cli(
            "add-person", "--name", "Tommy Miller", "--relationship", "child", "--consent", "parent_of_minor"
        )
        self.assertEqual((rc, pid_out.strip()), (0, "2"))

        # Before guardian filer or own email, minor is skipped by pack.
        rc, out, err = self.cli("pack")
        self.assertEqual(rc, 0)
        self.assertIn("skip Tommy Miller", err)
        self.assertNotIn('"Tommy Miller"', out)

        # Recording guardian mode unlocks the minor's intake under the parent's inbox.
        rc, _, err = self.cli("record-filer", "--person-id", "2", "--mode", "guardian", "--inbox", "linda@example.com")
        self.assertEqual(rc, 0, err)

        rc, out, err = self.cli("pack")
        self.assertEqual(rc, 0)
        self.assertIn('"Tommy Miller"', out)
        self.assertNotIn("skip Tommy Miller", err)

        # Listing can now be recorded for the minor too.
        rc, lid_out, err = self.cli(
            "add-listing", "--person-id", "2", "--broker", "Spokeo",
            "--url", "https://www.spokeo.com/Tommy-Miller/Georgia",
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(lid_out.strip(), "1")

        # law-request uses the guardian's reply inbox instead of a bracketed placeholder.
        rc, req_out, err = self.cli("law-request", "--person-id", "2", "--controller", "Example Broker")
        self.assertEqual(rc, 0, err)
        self.assertIn("Reply to: linda@example.com", req_out)

    def test_cross_state_family_and_friends_keep_their_own_residency_and_timezone(self) -> None:
        self.assertEqual(self.cli("add-primary", "--name", "Linda Miller", "--region", "GA")[0], 0)
        self.assertEqual(self.cli("intake-complete", "--person-id", "1")[0], 0)

        # Elderly dad lives in California while mom lives in Georgia.
        rc, pid_out, err = self.cli(
            "add-person", "--name", "George Jones", "--relationship", "parent",
            "--consent", "authorized_agent", "--country", "US", "--region", "CA", "--timezone", "Pacific",
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(pid_out.strip(), "2")
        self.assertEqual(self.cli("add-ident", "--person-id", "2", "--kind", "email", "--value", "george@example.com")[0], 0)
        self.assertEqual(self.cli("attest-residency", "--person-id", "2", "--region", "CA", "--confirm")[0], 0)

        # Friend in Texas.
        rc, fid_out, err = self.cli(
            "add-person", "--name", "Sam Friend", "--relationship", "other",
            "--consent", "authorized_agent", "--country", "US", "--region", "TX", "--timezone", "Central",
        )
        self.assertEqual(rc, 0, err)
        self.assertEqual(fid_out.strip(), "3")

        with self.connect(readonly=True) as con:
            dad = dict(con.execute("SELECT residency_country, residency_region, timezone FROM person WHERE id = 2").fetchone())
            friend = dict(con.execute("SELECT residency_country, residency_region, timezone FROM person WHERE id = 3").fetchone())
        self.assertEqual(dad, {"residency_country": "US", "residency_region": "CA", "timezone": "America/Los_Angeles"})
        self.assertEqual(friend, {"residency_country": "US", "residency_region": "TX", "timezone": "America/Chicago"})

        # law-plan for dad sees CA with no mismatch warning.
        rc, plan_out, err = self.cli("law-plan", "--person-id", "2")
        self.assertEqual(rc, 0, err)
        self.assertIn("us-ca@", plan_out)
        self.assertNotIn("differs from CA", plan_out)

    def test_update_person_modifies_one_person_and_drop_filed(self) -> None:
        self.assertEqual(self.cli("add-primary", "--name", "Linda Miler", "--region", "CA")[0], 0)
        self.assertEqual(self.cli("add-person", "--name", "Bob Miller", "--relationship", "spouse", "--consent", "authorized_agent")[0], 0)

        rc, out, err = self.cli(
            "update-person", "--person-id", "1", "--name", "Linda Miller",
            "--timezone", "Eastern", "--drop-filed", "1",
        )
        self.assertEqual((rc, out.strip()), (0, "ok"), err)

        with self.connect(readonly=True) as con:
            p1 = dict(con.execute("SELECT legal_name, timezone, drop_filed FROM person WHERE id = 1").fetchone())
            p2 = dict(con.execute("SELECT legal_name, timezone, drop_filed FROM person WHERE id = 2").fetchone())
        self.assertEqual(p1, {"legal_name": "Linda Miller", "timezone": "America/New_York", "drop_filed": 1})
        self.assertEqual(p2, {"legal_name": "Bob Miller", "timezone": "UTC", "drop_filed": 0})

    def test_reply_filed_and_reply_sync_listing_status_and_recap_keeps_dates(self) -> None:
        self.assertEqual(self.cli("add-primary", "--name", "Linda Miller", "--region", "GA")[0], 0)
        self.assertEqual(self.cli("intake-complete", "--person-id", "1")[0], 0)
        rc, lid_out, err = self.cli(
            "add-listing", "--person-id", "1", "--broker", "Whitepages",
            "--url", "https://www.whitepages.com/name/Linda-Miller/Marietta-GA",
        )
        self.assertEqual((rc, lid_out.strip()), (0, "1"), err)

        # reply --filed moves listing from found -> filed so report never says "not yet filed".
        rc, _, err = self.cli(
            "reply", "--person-id", "1", "--broker", "Whitepages",
            "--listing-id", "1", "--received", "2026-12-01", "--filed",
        )
        self.assertEqual(rc, 0, err)
        rc, report_md, _ = self.cli("report")
        self.assertEqual(rc, 0)
        self.assertIn("1 listing: 0 gone, 1 in progress.", report_md)
        self.assertNotIn("not yet filed", report_md)
        self.assertIn("| Whitepages | Filed |", report_md)

        # A needs_id reply flips listing to blocked.
        rc, _, err = self.cli(
            "reply", "--case-id", "1",
            "--text", "Please upload a copy of your driver's license to verify your identity.",
        )
        self.assertEqual(rc, 0, err)
        rc, report_md, _ = self.cli("report")
        self.assertIn("| Whitepages | Blocked |", report_md)

        # Recap LAST EVENTS must preserve the YYYY-MM-DD date (not redact it as a phone number).
        rc, recap, _ = self.cli("recap")
        self.assertEqual(rc, 0)
        self.assertRegex(recap, r"LAST EVENTS:\n  \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z ")

    def test_dashboard_hides_drop_badge_for_non_california_resident(self) -> None:
        self.assertEqual(self.cli("add-primary", "--name", "Linda Miller", "--region", "GA")[0], 0)
        self.assertEqual(self.cli("intake-complete", "--person-id", "1")[0], 0)
        report_ga = ryd.report_from_db(self.db, 1)
        html_ga = ryd.render_html(report_ga, live=False)
        self.assertNotIn("DROP not filed", html_ga)

        # California resident still sees DROP not filed until marked filed.
        self.assertEqual(
            self.cli("add-person", "--name", "George Jones", "--relationship", "parent",
                     "--consent", "authorized_agent", "--country", "US", "--region", "CA")[0],
            0,
        )
        html_ca = ryd.render_html(ryd.report_from_db(self.db, 2), live=False)
        self.assertIn("DROP not filed", html_ca)

    def test_human_timezone_aliases_normalize_in_settings(self) -> None:
        rc, out, err = self.cli("settings", "--timezone", "Eastern")
        self.assertEqual(rc, 0, err)
        self.assertIn("timezone=America/New_York", out)
        rc, out, err = self.cli("settings", "--timezone", "PST")
        self.assertEqual(rc, 0, err)
        self.assertIn("timezone=America/Los_Angeles", out)

    def test_recap_surfaces_other_household_members_without_leaking_names(self) -> None:
        self.assertEqual(self.cli("add-primary", "--name", "Linda Miller", "--region", "GA")[0], 0)
        self.assertEqual(self.cli("add-ident", "--person-id", "1", "--kind", "email", "--value", "linda@example.com")[0], 0)
        self.assertEqual(self.cli("intake-complete", "--person-id", "1")[0], 0)

        # California parent with a listing that needs attention and DROP pending.
        self.assertEqual(
            self.cli(
                "add-person", "--name", "George Jones", "--relationship", "parent",
                "--consent", "authorized_agent", "--country", "US", "--region", "CA", "--timezone", "Pacific",
            )[0],
            0,
        )
        self.assertEqual(self.cli("add-ident", "--person-id", "2", "--kind", "email", "--value", "george@example.com")[0], 0)
        self.assertEqual(
            self.cli(
                "add-listing", "--person-id", "2", "--broker", "Spokeo",
                "--url", "https://www.spokeo.com/George-Jones/California",
            )[0],
            0,
        )
        self.assertEqual(
            self.cli(
                "reply", "--person-id", "2", "--broker", "Spokeo",
                "--listing-id", "1", "--received", "2026-12-01", "--filed",
            )[0],
            0,
        )
        self.assertEqual(
            self.cli(
                "reply", "--case-id", "1",
                "--text", "Please upload your driver's license to verify your identity.",
            )[0],
            0,
        )

        # Minor child whose intake is not complete yet.
        self.assertEqual(
            self.cli("add-person", "--name", "Tommy Miller", "--relationship", "child", "--consent", "parent_of_minor")[0],
            0,
        )

        # Unconfirmed spouse.
        self.assertEqual(
            self.cli("add-person", "--name", "Bob Miller", "--relationship", "spouse", "--consent", "unconfirmed")[0],
            0,
        )

        rc, recap, err = self.cli("recap")
        self.assertEqual(rc, 0, err)
        self.assertIn("OTHER PEOPLE (3):", recap)
        self.assertIn("#2 Parent: 1 listing (0 gone), 1 blocked, 1 need you, CA DROP pending", recap)
        self.assertIn("#3 Child: intake incomplete", recap)
        self.assertIn("#4 Spouse: unconfirmed consent", recap)
        # Strict privacy: no legal names or emails in default recap.
        for pii in ("Linda Miller", "George Jones", "Tommy Miller", "Bob Miller", "george@example.com"):
            self.assertNotIn(pii, recap)

    def test_next_labels_people_on_multi_person_queue_only(self) -> None:
        self.assertEqual(self.cli("add-primary", "--name", "Linda Miller", "--region", "GA")[0], 0)
        self.assertEqual(self.cli("add-ident", "--person-id", "1", "--kind", "email", "--value", "linda@example.com")[0], 0)
        self.assertEqual(self.cli("intake-complete", "--person-id", "1")[0], 0)

        self.assertEqual(
            self.cli(
                "add-person", "--name", "George Jones", "--relationship", "parent",
                "--consent", "authorized_agent", "--country", "US", "--region", "CA",
            )[0],
            0,
        )
        self.assertEqual(self.cli("add-ident", "--person-id", "2", "--kind", "email", "--value", "george@example.com")[0], 0)

        self.assertEqual(
            self.cli("reply", "--person-id", "1", "--broker", "Whitepages", "--received", "2026-12-01", "--filed")[0],
            0,
        )
        self.assertEqual(
            self.cli("reply", "--person-id", "2", "--broker", "Spokeo", "--received", "2026-12-01", "--filed")[0],
            0,
        )

        # Household-wide next shows privacy-safe [person N Label] tags.
        rc, out_all, err = self.cli("next", "--on", "2026-12-02")
        self.assertEqual(rc, 0, err)
        self.assertIn("case 1 [person 1 You] Whitepages:", out_all)
        self.assertIn("case 2 [person 2 Parent] Spokeo:", out_all)
        self.assertNotIn("Linda Miller", out_all)
        self.assertNotIn("George Jones", out_all)

        # JSON output always includes person_id and person_label.
        rc, out_json, err = self.cli("next", "--on", "2026-12-02", "--json")
        self.assertEqual(rc, 0, err)
        data = json.loads(out_json)
        by_case = {item["case_id"]: item for item in data["items"]}
        self.assertEqual((by_case[1]["person_id"], by_case[1]["person_label"]), (1, "You"))
        self.assertEqual((by_case[2]["person_id"], by_case[2]["person_label"]), (2, "Parent"))

        # Single-person filter keeps output concise without the [person ...] tag.
        rc, out_one, err = self.cli("next", "--person-id", "1", "--on", "2026-12-02")
        self.assertEqual(rc, 0, err)
        self.assertIn("case 1 Whitepages:", out_one)
        self.assertNotIn("[person 1", out_one)

    def test_update_person_name_adds_new_name_to_search_pack(self) -> None:
        self.assertEqual(self.cli("add-primary", "--name", "Linda Miller", "--region", "GA")[0], 0)
        self.assertEqual(self.cli("add-ident", "--person-id", "1", "--kind", "email", "--value", "linda@example.com")[0], 0)
        self.assertEqual(self.cli("intake-complete", "--person-id", "1")[0], 0)
        self.assertEqual(
            self.cli("add-person", "--name", "Tommy Miller", "--relationship", "child", "--consent", "parent_of_minor")[0],
            0,
        )
        self.assertEqual(self.cli("record-filer", "--person-id", "2", "--mode", "guardian", "--inbox", "linda@example.com")[0], 0)
        self.assertEqual(self.cli("update-person", "--person-id", "2", "--name", "Thomas Miller")[0], 0)

        rc, pack_out, err = self.cli("pack", "--person-id", "2")
        self.assertEqual(rc, 0, err)
        self.assertIn('"Thomas Miller"', pack_out)
        self.assertIn('"Tommy Miller"', pack_out)

    def test_reply_by_case_id_verifies_link_against_stored_listing_domain(self) -> None:
        self.assertEqual(self.cli("add-primary", "--name", "Linda Miller", "--region", "GA")[0], 0)
        self.assertEqual(self.cli("add-ident", "--person-id", "1", "--kind", "email", "--value", "linda@example.com")[0], 0)
        self.assertEqual(self.cli("intake-complete", "--person-id", "1")[0], 0)
        self.assertEqual(
            self.cli("add-listing", "--person-id", "1", "--broker", "Spokeo", "--url", "https://www.spokeo.com/Linda-Miller/Georgia")[0],
            0,
        )
        self.assertEqual(
            self.cli("reply", "--person-id", "1", "--broker", "Spokeo", "--listing-id", "1", "--received", "2026-12-01", "--filed")[0],
            0,
        )
        rc, out_json, err = self.cli(
            "reply", "--case-id", "1", "--json",
            "--text", "Please click the confirmation link: https://www.spokeo.com/optout/verify?token=abc",
        )
        self.assertEqual(rc, 0, err)
        data = json.loads(out_json)
        self.assertEqual(data["reply_class"], "verify_link")
        self.assertEqual(len(data["links"]), 1)
        self.assertTrue(data["links"][0]["ok_to_open"])
        self.assertIn("matches the broker domain", data["links"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
