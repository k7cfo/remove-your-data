# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Reply case state machine: appeal loop, stale drafts, re-file, duplicate cases, recheck clocks."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from test_reply import FIXTURES, _broker, _listing, _person, ryd  # also puts scripts/ on sys.path

import ryd_reply  # noqa: E402

REFUSED = (FIXTURES / "refused.txt").read_text(encoding="utf-8")
RECEIVED = "We have received your request. Reference number 5."


class CaseStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-case-")
        self.ws = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.ws)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def connect(self) -> sqlite3.Connection:
        return ryd.connect(self.db, readonly=False)

    def seed(self, region: str = "CA") -> tuple[int, int, int]:
        with self.connect() as con:
            pid = _person(con, region=region)
            bid = _broker(con)
            lid = _listing(con, pid, bid)
            con.commit()
        return pid, bid, lid

    def reply(self, con, pid, bid, text, day, **kw):
        return ryd_reply.record_reply(
            con, workspace=self.ws, person_id=pid, broker_id=bid, text=text, today=day, **kw,
        )

    def test_appeal_marked_sent_does_not_redraft(self) -> None:
        pid, bid, _lid = self.seed("OR")
        with self.connect() as con:
            ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05",
                                 today=date(2026, 1, 6))
            self.reply(con, pid, bid, REFUSED, date(2026, 2, 1))
            first = ryd_reply.prepare_next(con, today=date(2026, 2, 1), person_id=pid)
            case_id = first["items"][0]["case_id"]
            self.assertEqual(first["items"][0]["draft_kind"], "appeal")
            ryd_reply.mark_sent(con, case_id=case_id, today=date(2026, 2, 2))
            again = ryd_reply.prepare_next(con, today=date(2026, 2, 3), person_id=pid)
            row = con.execute("SELECT draft_status FROM broker_case WHERE id = ?", (case_id,)).fetchone()
        item = again["items"][0]
        self.assertIsNone(item["draft_kind"])
        self.assertEqual(item["bucket"], "waiting")
        self.assertIn("appeal marked sent; waiting on the controller", item["action"])
        self.assertEqual(row["draft_status"], "sent")

    def test_new_reply_clears_unsent_draft_and_keeps_removal_claim(self) -> None:
        pid, bid, _lid = self.seed()
        with self.connect() as con:
            opened = ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05",
                                          today=date(2026, 1, 6))
            case_id = opened["case_id"]
            drafted = ryd_reply.prepare_next(con, today=date(2026, 2, 20), person_id=pid)
            self.assertEqual(drafted["items"][0]["draft_kind"], "follow_up")
            self.reply(con, pid, bid, "We have removed your listing.", date(2026, 2, 21))
            row = dict(con.execute("SELECT * FROM broker_case WHERE id = ?", (case_id,)).fetchone())
            with self.assertRaises(ValueError):
                ryd_reply.mark_sent(con, case_id=case_id, today=date(2026, 2, 21))
            self.assertEqual(row["status"], "claimed_removed")
            self.assertIsNone(row["draft_kind"])
            self.assertIsNone(row["draft_text"])
            self.assertIsNone(row["draft_sha256"])
            recheck_due = row["recheck_due_on"]
            self.assertEqual(recheck_due, "2026-02-28")
            late = self.reply(con, pid, bid, RECEIVED, date(2026, 3, 5))
            blank = self.reply(con, pid, bid, "Thanks for the note, ttyl.", date(2026, 3, 6))
            row = dict(con.execute("SELECT * FROM broker_case WHERE id = ?", (case_id,)).fetchone())
            replies = con.execute("SELECT COUNT(*) FROM broker_reply WHERE case_id = ?", (case_id,)).fetchone()[0]
        self.assertEqual(late["status"], "claimed_removed")
        self.assertEqual(blank["status"], "claimed_removed")
        self.assertEqual(row["status"], "claimed_removed")
        self.assertEqual(row["reply_class"], "removed")
        self.assertEqual(row["recheck_due_on"], recheck_due)
        self.assertEqual(replies, 3)

    def test_acknowledgement_does_not_close_a_reopened_case(self) -> None:
        pid, bid, lid = self.seed()
        with self.connect() as con:
            out = self.reply(con, pid, bid, "We have removed your listing.", date(2026, 2, 1),
                             listing_id=lid, received_on="2026-01-05")
            ryd_reply.recheck(con, case_id=out["case_id"], outcome="present", today=date(2026, 2, 3))
            ack = self.reply(con, pid, bid, RECEIVED, date(2026, 2, 4), listing_id=lid)
            status = con.execute("SELECT status FROM broker_case WHERE id = ?", (out["case_id"],)).fetchone()[0]
        self.assertEqual(ack["status"], "reopened")
        self.assertEqual(status, "reopened")

    def test_refile_after_refusal_resets_case_and_clock(self) -> None:
        pid, bid, lid = self.seed()
        with self.connect() as con:
            first = ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05",
                                         today=date(2026, 1, 6), listing_id=lid)
            self.reply(con, pid, bid, REFUSED, date(2026, 2, 1), listing_id=lid)
            con.execute("UPDATE broker_case SET silence_rung = 2 WHERE id = ?", (first["case_id"],))
            second = ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-03-01",
                                          today=date(2026, 3, 2), listing_id=lid)
            row = dict(con.execute("SELECT * FROM broker_case WHERE id = ?", (first["case_id"],)).fetchone())
            clocks = [dict(r) for r in con.execute(
                "SELECT status, started_at_utc, due_at_utc FROM clock WHERE kind = 'legal_response' ORDER BY id")]
        self.assertEqual(second["case_id"], first["case_id"])
        self.assertEqual(row["status"], "waiting")
        self.assertIsNone(row["reply_class"])
        self.assertEqual(row["silence_rung"], 0)
        self.assertIsNone(row["draft_kind"])
        self.assertEqual(second["next"]["bucket"], "waiting")
        self.assertEqual([c["status"] for c in clocks], ["done", "open"])
        self.assertTrue(clocks[1]["started_at_utc"].startswith("2026-03-01"))
        self.assertTrue(clocks[1]["due_at_utc"].startswith("2026-04-15"))

    def test_reply_about_second_listing_lands_on_its_own_case(self) -> None:
        pid, bid, lid = self.seed()
        with self.connect() as con:
            con.execute(
                "INSERT INTO listing (person_id, broker_id, url, status, created_at_utc, updated_at_utc) "
                "VALUES (?, ?, 'https://example.com/people/sam-two', 'filed', 'x', 'x')", (pid, bid),
            )
            lid2 = con.execute("SELECT MAX(id) FROM listing").fetchone()[0]
            one = ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05",
                                       today=date(2026, 1, 6), listing_id=lid)
            two = ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05",
                                       today=date(2026, 1, 6), listing_id=lid2)
            out = self.reply(con, pid, bid, RECEIVED, date(2026, 1, 8), listing_id=lid)
            count = con.execute("SELECT COUNT(*) FROM broker_case").fetchone()[0]
            with self.assertRaises(ValueError):
                self.reply(con, pid, bid, RECEIVED, date(2026, 1, 9))
        self.assertEqual(out["case_id"], one["case_id"])
        self.assertNotEqual(one["case_id"], two["case_id"])
        self.assertEqual(count, 2)

    def test_explicit_case_id_rejects_a_gone_case(self) -> None:
        pid, bid, lid = self.seed()
        with self.connect() as con:
            out = self.reply(con, pid, bid, "We have removed your listing.", date(2026, 2, 1), listing_id=lid)
            ryd_reply.recheck(con, case_id=out["case_id"], outcome="missing", today=date(2026, 2, 2))
            with self.assertRaises(ValueError):
                self.reply(con, pid, bid, RECEIVED, date(2026, 2, 3), case_id=out["case_id"])

    def test_reply_without_request_id_keeps_the_linked_request_clock(self) -> None:
        pid, bid, _lid = self.seed()
        with self.connect() as con:
            req = ryd.create_law_request(con, pid, "Example Broker", rights=["delete"], received_on="2026-01-05")
            con.execute("UPDATE privacy_request SET extended_on = '2026-02-10' WHERE id = ?", (req["id"],))
            opened = ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05",
                                          today=date(2026, 1, 6), request_id=req["id"])
            before = con.execute("SELECT due_on FROM broker_case WHERE id = ?", (opened["case_id"],)).fetchone()[0]
            self.reply(con, pid, bid, RECEIVED, date(2026, 1, 20))
            after = con.execute("SELECT due_on FROM broker_case WHERE id = ?", (opened["case_id"],)).fetchone()[0]
        self.assertEqual(before, "2026-04-05")
        self.assertEqual(after, before)

    def test_recheck_missing_is_scoped_to_the_listing_and_idempotent(self) -> None:
        pid, bid, lid = self.seed()
        with self.connect() as con:
            con.execute(
                "INSERT INTO listing (person_id, broker_id, url, status, created_at_utc, updated_at_utc) "
                "VALUES (?, ?, 'https://example.com/people/sam-two', 'filed', 'x', 'x')", (pid, bid),
            )
            lid2 = con.execute("SELECT MAX(id) FROM listing").fetchone()[0]
            one = ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05",
                                       today=date(2026, 1, 6), listing_id=lid)
            ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05",
                                 today=date(2026, 1, 6), listing_id=lid2)
            ryd_reply.recheck(con, case_id=one["case_id"], outcome="present", today=date(2026, 1, 10))
            self.assertEqual(con.execute("SELECT COUNT(*) FROM leftover WHERE open = 1").fetchone()[0], 1)
            ryd_reply.recheck(con, case_id=one["case_id"], outcome="missing", today=date(2026, 1, 11))
            ryd_reply.recheck(con, case_id=one["case_id"], outcome="missing", today=date(2026, 1, 12))
            other = con.execute(
                "SELECT COUNT(*) FROM clock WHERE listing_id = ? AND kind = 'legal_response' AND status = 'open'",
                (lid2,)).fetchone()[0]
            relist = con.execute(
                "SELECT COUNT(*) FROM clock WHERE listing_id = ? AND kind = 'relist_90d' AND status = 'open'",
                (lid,)).fetchone()[0]
            left = con.execute("SELECT COUNT(*) FROM leftover WHERE listing_id = ? AND open = 1", (lid,)).fetchone()[0]
        self.assertEqual(other, 1)
        self.assertEqual(relist, 1)
        self.assertEqual(left, 0)


if __name__ == "__main__":
    unittest.main()
