# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Approval note stays out of the letter; no draft is stored without a reply address. Synthetic people only."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from test_reply import FIXTURES, _broker, _listing, _person, ryd, ryd_laws, ryd_reply


class DraftNoteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-note-")
        self.ws = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.ws)
        self.con = ryd.connect(self.db, readonly=False)

    def tearDown(self) -> None:
        self.con.close()
        self.tmp.cleanup()

    def refused(self, region: str = "OR", *, inbox: bool = True) -> int:
        pid = _person(self.con, region=region)
        if not inbox:
            self.con.execute("DELETE FROM identifier WHERE person_id = ?", (pid,))
        bid = _broker(self.con)
        _listing(self.con, pid, bid)
        ryd_reply.open_filed(self.con, person_id=pid, broker_id=bid, received_on="2026-01-05", today=date(2026, 1, 6))
        ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=pid, broker_id=bid,
            text=(FIXTURES / "refused.txt").read_text(encoding="utf-8"), today=date(2026, 2, 1),
        )
        return pid

    def test_appeal_draft_is_the_letter_and_the_note_is_separate(self) -> None:
        pid = self.refused()
        item = ryd_reply.prepare_next(self.con, today=date(2026, 2, 1), person_id=pid)["groups"]["needs_you"][0]
        self.assertEqual(item["draft_kind"], "appeal")
        self.assertNotIn("Do not send this unless", item["draft_text"])
        self.assertNotIn("Basis:", item["draft_text"])
        self.assertNotIn("This is not legal advice.", item["draft_text"])
        self.assertTrue(item["draft_note"].startswith("This is not legal advice."))
        self.assertIn("Do not send this unless the person approves it. Basis:", item["draft_note"])
        row = self.con.execute("SELECT draft_text, draft_sha256 FROM broker_case WHERE id = ?", (item["case_id"],)).fetchone()
        self.assertEqual(row["draft_text"], item["draft_text"])
        self.assertEqual(row["draft_sha256"], ryd_reply.sha256_text(item["draft_text"]))

    def test_regulator_draft_starts_at_the_subject_line(self) -> None:
        text = ryd_reply.render_draft(
            "regulator", {"broker": "Example Broker", "name": "Sam Example", "received_on": "2026-01-05",
                          "listing_url": "https://example.com/people/sam-example"}, "basis text",
        )
        self.assertTrue(text.startswith("Subject:"))
        self.assertNotIn("Do not send this unless", text)
        note = ryd_reply.draft_note("regulator", "basis text")
        self.assertIn("Basis: basis text", note)
        self.assertIn("Fill the bracketed lines before sending", note)
        self.assertNotIn("Fill the bracketed lines", text)  # the warning is in the note, never the letter
        self.assertNotIn("Fill the bracketed lines", ryd_reply.draft_note("appeal", "basis text"))
        self.assertIsNone(ryd_reply.draft_note("follow_up", "basis text"))

    def test_format_queue_prints_the_note_above_the_draft(self) -> None:
        pid = self.refused()
        queue = ryd_reply.prepare_next(self.con, today=date(2026, 2, 1), person_id=pid)
        out = ryd_reply.format_queue(queue)
        self.assertLess(out.index("Do not send this unless"), out.index("draft awaiting approval:"))
        self.assertIn("note, not part of the letter:", out)

    def test_public_queue_drops_the_note_with_the_draft(self) -> None:
        pid = self.refused()
        queue = ryd_reply.prepare_next(self.con, today=date(2026, 2, 1), person_id=pid)
        for item in ryd_reply.public_queue(queue)["items"]:
            self.assertNotIn("draft_note", item)
            self.assertNotIn("draft_text", item)

    def test_appeal_without_a_reply_address_is_a_question_not_a_draft(self) -> None:
        pid = self.refused(inbox=False)
        queue = ryd_reply.prepare_next(self.con, today=date(2026, 2, 1), person_id=pid)
        item = queue["groups"]["needs_you"][0]
        self.assertIsNone(item["draft_kind"])
        self.assertTrue(item["ask_user"])
        self.assertNotIn("draft_text", item)
        self.assertEqual(
            item["action"], "needs you: add a reply address for this person before an appeal can be drafted",
        )
        stored = self.con.execute("SELECT draft_text, draft_status FROM broker_case WHERE id = ?", (item["case_id"],)).fetchone()
        self.assertIsNone(stored["draft_text"])
        self.assertIsNone(stored["draft_status"])
        for every in queue["items"]:
            self.assertNotIn(ryd_laws.REPLY_PLACEHOLDER, str(every))

    def test_render_appeal_refuses_a_missing_reply_address(self) -> None:
        row = {"broker": "Example Broker", "name": "Sam Example", "received_on": "2026-01-05", "region": "OR",
               "attested_region": "OR", "sender": "self", "inbox": None}
        with self.assertRaises(ValueError) as ctx:
            ryd_reply.render_draft("appeal", row, "basis", date(2026, 2, 1))
        self.assertIn("reply address", str(ctx.exception))
        row["inbox"] = "sam.example@example.com"
        text = ryd_reply.render_draft("appeal", row, "basis", date(2026, 2, 1))
        self.assertIn("sam.example@example.com", text)
        self.assertNotIn(ryd_laws.REPLY_PLACEHOLDER, text)


if __name__ == "__main__":
    unittest.main()
