# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Broker-facing reply letters: who writes, which right, names and URLs intact. Synthetic people only."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from test_reply import REPO, _broker, _listing, _person, ryd, ryd_reply

BASIS = "statutory response: 45 calendar days from 2026-01-05 (1798.130(a)(2)(A); us-ca@2026.10.29)"
DASH_NAME = "Mary Smith–Jones"
DASH_URL = "https://example.com/people/mary--smith"


def _row(**over: object) -> dict:
    row = {
        "broker": "Example Broker", "name": "Sam Example", "received_on": "2026-01-05",
        "listing_url": "https://example.com/people/sam-example", "rights": ["delete", "opt_out"],
        "sender": "self", "wait_days": 45, "wait_day_type": "calendar",
        "wait_cite": "1798.130(a)(2)(A)", "wait_anchor": "2026-01-05",
    }
    row.update(over)
    return row


class LetterTests(unittest.TestCase):
    def test_names_and_urls_survive_dash_stripping(self) -> None:
        row = _row(name=DASH_NAME, listing_url=DASH_URL)
        for kind in ("follow_up", "final_notice", "regulator"):
            text = ryd_reply.render_draft(kind, row, BASIS)
            self.assertIn(DASH_NAME, text, kind)
            self.assertIn(DASH_URL, text, kind)
            self.assertNotIn("Smith, Jones", text, kind)
            self.assertNotIn("mary, smith", text, kind)

    def test_template_dashes_still_become_commas(self) -> None:
        self.assertEqual(ryd_reply.strip_dashes("a — b – c -- d"), "a, b, c, d")
        self.assertEqual(ryd_reply.strip_dashes("Smith-Jones"), "Smith-Jones")

    def test_regulator_subject_has_no_stray_spaces(self) -> None:
        text = ryd_reply.render_draft("regulator", _row(), BASIS)
        subject = next(line for line in text.splitlines() if line.startswith("Subject:"))
        # separator wording differs across branches (', ' vs ': '), so check the shape, not the punctuation
        self.assertRegex(
            subject,
            r"^Subject: Failure to delete personal information[,:] Example Broker, https://example\.com/people/sam-example$",
        )
        self.assertNotIn("  ", subject)
        self.assertNotIn(" ,", subject)
        self.assertNotRegex(subject, r"[,:;]\s*$")

    def test_parent_letter_names_the_child_and_the_guardian(self) -> None:
        for kind in ("follow_up", "final_notice"):
            text = ryd_reply.render_draft(kind, _row(sender="parent"), BASIS)
            self.assertIn("my child Sam Example", text)
            self.assertNotIn("my child, Sam Example", text)
            self.assertIn("I am the parent or legal guardian of the person this record is about.", text)
            self.assertIn("Regards,\nOn behalf of Sam Example", text)
            self.assertNotIn("I am the person this record is about", text)
            self.assertNotIn("about me", text)

    def test_agent_letter_names_the_agent_role(self) -> None:
        text = ryd_reply.render_draft("follow_up", _row(sender="agent"), BASIS)
        self.assertIn("I am the authorized agent of the person this record is about.", text)
        self.assertIn("Regards,\nOn behalf of Sam Example", text)
        self.assertNotIn("I am the person this record is about", text)

    def test_access_and_portability_copies_go_to_the_person_not_the_agent(self) -> None:
        for sender in ("agent", "parent"):
            for right, phrase in (("access", "a copy"), ("portability", "a portable copy")):
                with self.subTest(sender=sender, right=right):
                    text = ryd_reply.render_draft("follow_up", _row(sender=sender, rights=[right]), BASIS)
                    self.assertIn(f"give the person {phrase} of the personal information you hold about", text)
                    self.assertNotIn("give me", text)
        mine = ryd_reply.render_draft("follow_up", _row(rights=["portability"]), BASIS)
        self.assertIn("give me a portable copy", mine)

    def test_self_and_household_letters_are_unchanged_in_voice(self) -> None:
        for sender in ("self", "household"):
            text = ryd_reply.render_draft("follow_up", _row(sender=sender), BASIS)
            self.assertIn("I am the person this record is about.", text)
            self.assertIn("about me", text)
            self.assertTrue(text.rstrip().endswith("Regards,\nSam Example"))

    def test_letter_asks_for_the_rights_that_were_requested(self) -> None:
        opt = ryd_reply.render_draft("follow_up", _row(rights=["opt_out"]), BASIS)
        self.assertIn("stop selling or sharing the personal information you hold about me", opt)
        self.assertNotIn("delete the personal information", opt)
        acc = ryd_reply.render_draft("final_notice", _row(rights=["access"]), BASIS)
        self.assertIn("give me a copy of the personal information you hold about me", acc)
        self.assertNotIn("delete the personal information", acc)
        both = ryd_reply.render_draft("follow_up", _row(rights=["delete", "opt_out"]), BASIS)
        self.assertIn("delete the personal information you publish about me and stop selling or sharing", both)

    def test_letter_has_no_internal_jargon(self) -> None:
        follow = ryd_reply.render_draft("follow_up", _row(), BASIS)
        self.assertIn("the 45-day response period (1798.130(a)(2)(A)) that began on 2026-01-05 has passed", follow)
        for jargon in ("statutory response", "us-ca@", "unverified", "operational", "ledger"):
            self.assertNotIn(jargon, follow)
        final = ryd_reply.render_draft(
            "final_notice", _row(wait_anchor="2026-03-01"),
            "operational escalation, 45 calendar days from 2026-03-01. Whether the statute requires another period is unverified.",
        )
        self.assertIn("the response period I allowed after my follow-up of 2026-03-01 has passed", final)
        for jargon in ("operational", "unverified", "statute requires", "ledger"):
            self.assertNotIn(jargon, final)
        business = ryd_reply.render_draft("follow_up", _row(wait_days=15, wait_day_type="business"), BASIS)
        self.assertIn("the 15-business-day response period", business)

    def test_no_listing_url_omits_the_listing_line(self) -> None:
        for kind in ("follow_up", "final_notice"):
            text = ryd_reply.render_draft(kind, _row(listing_url=None), BASIS)
            self.assertNotIn("Listing:", text)
            self.assertNotIn("ledger", text)
            self.assertIn("Name as listed: Sam Example\n\nRegards,", text)
        with_url = ryd_reply.render_draft("follow_up", _row(), BASIS)
        self.assertIn("Name as listed: Sam Example\nListing: https://example.com/people/sam-example\n\nRegards,", with_url)

    def test_appeal_templates_carry_no_dashes_to_strip(self) -> None:
        for path in (REPO / "laws" / "templates").glob("*.txt"):
            body = path.read_text(encoding="utf-8")
            self.assertNotRegex(body, "[–—]|--", path.name)

    def test_appeal_keeps_a_dashed_name(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-letters-") as tmp:
            ws = Path(tmp) / "ws"
            db = ryd.init_workspace(ws)
            with ryd.connect(db, readonly=False) as con:
                pid = _person(con, region="OR", name=DASH_NAME)
                bid = _broker(con)
                _listing(con, pid, bid)
                ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05", today=date(2026, 1, 6))
                text = (REPO / "tests" / "fixtures" / "replies" / "refused.txt").read_text(encoding="utf-8")
                ryd_reply.record_reply(con, workspace=ws, person_id=pid, broker_id=bid, text=text, today=date(2026, 2, 1))
                out = ryd_reply.prepare_next(con, today=date(2026, 2, 1), person_id=pid)
        draft = out["groups"]["needs_you"][0]["draft_text"]
        self.assertIn(DASH_NAME, draft)
        self.assertNotIn("Smith, Jones", draft)

    def test_queue_draft_uses_the_stored_window_and_sender(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-letters-") as tmp:
            ws = Path(tmp) / "ws"
            db = ryd.init_workspace(ws)
            with ryd.connect(db, readonly=False) as con:
                pid = _person(con)
                bid = _broker(con)
                ryd_reply.open_filed(
                    con, person_id=pid, broker_id=bid, received_on="2026-01-02", today=date(2026, 1, 3),
                    rights=["opt_out"],
                )
                out = ryd_reply.prepare_next(con, today=date(2026, 2, 1), person_id=pid)
        draft = out["groups"]["overdue"][0]["draft_text"]
        self.assertIn("the 15-business-day response period", draft)
        self.assertIn("stop selling or sharing", draft)
        self.assertNotIn("delete the personal information", draft)


if __name__ == "__main__":
    unittest.main()
