# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""State machine, clock lifecycle, and legal-drafting regression tests for ryd_reply. Synthetic only."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from test_reply import FIXTURES, _broker, _listing, _person, ryd, ryd_reply

REFUSED = (FIXTURES / "refused.txt").read_text(encoding="utf-8")


class ReplyStateAndDraftTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-state-")
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.ws)
        self.con = ryd.connect(self.db, readonly=False)
        self.addCleanup(self.con.close)

    def test_plan_case_keeps_gone_and_reopened_status_after_removed_reply(self) -> None:
        pid = _person(self.con, region="CA")
        bid = _broker(self.con)
        lid = _listing(self.con, pid, bid)
        out = ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=pid, broker_id=bid, listing_id=lid,
            text="Your listing has been removed from our site.", today=date(2026, 3, 1),
            received_on="2026-01-05",
        )
        cid = out["case_id"]
        ryd_reply.recheck(self.con, case_id=cid, outcome="missing", today=date(2026, 3, 2))
        q1 = ryd_reply.build_queue(self.con, today=date(2026, 3, 2), person_id=pid)
        self.assertEqual(q1["groups"]["gone"][0]["status"], "gone")
        ryd_reply.recheck(self.con, case_id=cid, outcome="present", today=date(2026, 4, 1))
        q2 = ryd_reply.build_queue(self.con, today=date(2026, 4, 1), person_id=pid)
        self.assertEqual(q2["groups"]["needs_you"][0]["status"], "reopened")

    def test_recheck_present_while_waiting_on_sent_appeal_does_not_fabricate_refusal(self) -> None:
        pid = _person(self.con, region="CO")
        bid = _broker(self.con)
        lid = _listing(self.con, pid, bid)
        ryd_reply.open_filed(self.con, person_id=pid, broker_id=bid, listing_id=lid,
                             received_on="2026-01-05", today=date(2026, 1, 6))
        ryd_reply.record_reply(self.con, workspace=self.ws, person_id=pid, broker_id=bid,
                               listing_id=lid, text=REFUSED, today=date(2026, 2, 1))
        p1 = ryd_reply.prepare_next(self.con, today=date(2026, 2, 1), person_id=pid)
        cid = p1["items"][0]["case_id"]
        self.assertEqual(p1["items"][0]["draft_kind"], "appeal")
        ryd_reply.mark_sent(self.con, case_id=cid, today=date(2026, 2, 2))
        ryd_reply.recheck(self.con, case_id=cid, outcome="present", today=date(2026, 2, 4))
        q = ryd_reply.build_queue(self.con, today=date(2026, 2, 4), person_id=pid)
        item = q["items"][0]
        self.assertEqual(item["bucket"], "waiting")
        self.assertIsNone(item["draft_kind"])
        self.assertNotIn("refused", item["action"].lower())

    def test_late_attestation_backfills_wait_days_and_prevents_same_day_escalation_collapse(self) -> None:
        self.con.execute(
            "INSERT INTO person (legal_name, residency_country, residency_region, timezone, "
            "relationship, consent_basis, active, drop_filed, intake_complete, created_at_utc) "
            "VALUES ('Sam Example', 'US', 'VA', 'UTC', 'self', 'self', 1, 0, 1, ?)",
            (ryd.utc_iso(),),
        )
        pid = int(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])
        bid = _broker(self.con)
        out = ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=pid, broker_id=bid,
            text="We have received your request.", today=date(2026, 1, 5), received_on="2026-01-01",
        )
        cid = out["case_id"]
        self.assertIsNone(
            self.con.execute("SELECT wait_days FROM broker_case WHERE id = ?", (cid,)).fetchone()[0]
        )
        ryd.record_attestation(self.con, pid, "VA", "2026-01-10")
        p1 = ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=pid)
        self.assertEqual(p1["items"][0]["draft_kind"], "follow_up")
        self.assertIn("45-day response period", p1["items"][0]["draft_text"])
        sent = ryd_reply.mark_sent(self.con, case_id=cid, today=date(2026, 2, 20))
        self.assertEqual(sent["due_on"], "2026-04-06")
        same_day = ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=pid)
        self.assertEqual(same_day["items"][0]["bucket"], "waiting")
        self.assertIsNone(same_day["items"][0]["draft_kind"])

    def test_universal_request_has_no_statutory_appeal_or_state_statute_citation(self) -> None:
        pid = _person(self.con, region="VA")
        bid = _broker(self.con)
        req = ryd.create_law_request(
            self.con, pid, "Example Broker", rights=["delete"],
            received_on="2026-01-05", today=date(2026, 1, 5), force_universal=True,
        )
        out = ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=pid, broker_id=bid,
            request_id=req["id"], text=REFUSED, today=date(2026, 2, 1),
        )
        self.assertTrue(any("No appeal is available" in g for g in out["guidance"]))
        q = ryd_reply.prepare_next(self.con, today=date(2026, 2, 1), person_id=pid)
        self.assertIsNone(q["items"][0]["draft_kind"])
        reg = ryd_reply.render_draft(
            "regulator",
            {"broker": "Example Broker", "name": "Sam Example", "region": "VA",
             "pack_id": "us-universal", "universal": True, "rights": ["opt_out"]},
            "basis",
        )
        self.assertNotIn("Virginia Consumer Data Protection Act", reg)
        self.assertIn("Subject: Failure to honor privacy request: Example Broker", reg)
        self.assertIn("stop selling or sharing", reg)
        self.assertNotIn("Failure to delete personal information", reg)

    def test_narrow_florida_uncovered_omits_fdbor_and_covered_keeps_60d_appeal_reminder(self) -> None:
        reg_uncovered = ryd_reply.render_draft(
            "regulator",
            {"broker": "Example Broker", "name": "Sam Example", "region": "FL",
             "pack_id": "us-universal", "controller_covered": False},
            "basis",
        )
        self.assertNotIn("Florida Digital Bill of Rights", reg_uncovered)
        self.assertIn("Other US:", reg_uncovered)

        pid = _person(self.con, region="FL")
        bid = _broker(self.con)
        req = ryd.create_law_request(
            self.con, pid, "Example Broker", rights=["delete"],
            received_on="2026-01-05", today=date(2026, 1, 5), controller_covered=True,
        )
        ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=pid, broker_id=bid,
            request_id=req["id"], text=REFUSED, today=date(2026, 1, 16),
        )
        p1 = ryd_reply.prepare_next(self.con, today=date(2026, 1, 16), person_id=pid)
        cid = p1["items"][0]["case_id"]
        self.assertEqual(p1["items"][0]["draft_kind"], "appeal")
        sent = ryd_reply.mark_sent(self.con, case_id=cid, today=date(2026, 1, 16))
        self.assertEqual(sent["due_on"], "2026-03-17")  # 60 days, matching plan_case

    def test_closed_request_stops_materialized_case_and_rejects_new_filings(self) -> None:
        pid = _person(self.con, region="CA")
        bid = _broker(self.con)
        req = ryd.create_law_request(
            self.con, pid, "Example Broker", rights=["delete"],
            received_on="2026-01-05", today=date(2026, 1, 5),
        )
        ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=pid)
        ryd.law_request_event(self.con, req["id"], "closed", "2026-02-22")
        q = ryd_reply.build_queue(self.con, today=date(2026, 3, 1), person_id=pid)
        self.assertEqual(q["items"], [])
        with self.assertRaisesRegex(ValueError, "already closed"):
            ryd_reply.open_filed(
                self.con, person_id=pid, broker_id=bid, received_on="2026-03-01",
                today=date(2026, 3, 1), request_id=req["id"],
            )

    def test_cross_listing_and_cross_broker_case_id_mismatch_rejected(self) -> None:
        pid = _person(self.con, region="CA")
        b1 = _broker(self.con, "Broker One")
        b2 = _broker(self.con, "Broker Two")
        l1 = _listing(self.con, pid, b1)
        now = ryd.utc_iso()
        self.con.execute(
            "INSERT INTO listing (person_id, broker_id, url, status, created_at_utc, updated_at_utc) "
            "VALUES (?, ?, 'https://example.com/people/two', 'filed', ?, ?)",
            (pid, b1, now, now),
        )
        l2 = int(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])
        c1 = ryd_reply.open_filed(
            self.con, person_id=pid, broker_id=b1, listing_id=l1,
            received_on="2026-01-05", today=date(2026, 1, 6),
        )["case_id"]
        with self.assertRaisesRegex(ValueError, "different listing"):
            ryd_reply.record_reply(
                self.con, workspace=self.ws, person_id=pid, broker_id=b1,
                listing_id=l2, case_id=c1, text=REFUSED, today=date(2026, 2, 1),
            )
        with self.assertRaisesRegex(ValueError, "different broker"):
            ryd_reply.record_reply(
                self.con, workspace=self.ws, person_id=pid, broker_id=b2,
                case_id=c1, text=REFUSED, today=date(2026, 2, 1),
            )
        self.assertEqual(
            self.con.execute("SELECT status FROM listing WHERE id = ?", (l2,)).fetchone()[0], "filed"
        )

    def test_refile_updates_rights_and_post_regulator_refusal_does_not_reappeal(self) -> None:
        pid = _person(self.con, region="CA")
        bid = _broker(self.con)
        lid = _listing(self.con, pid, bid)
        c1 = ryd_reply.open_filed(
            self.con, person_id=pid, broker_id=bid, listing_id=lid,
            received_on="2026-01-02", today=date(2026, 1, 3), rights=["opt_out"],
        )
        self.assertEqual(c1["next"]["due_on"], "2026-01-26")
        ryd_reply.open_filed(
            self.con, person_id=pid, broker_id=bid, listing_id=lid,
            received_on="2026-01-10", today=date(2026, 1, 11), rights=["delete"],
        )
        q = ryd_reply.build_queue(self.con, today=date(2026, 1, 12), person_id=pid)
        self.assertEqual(q["items"][0]["due_on"], "2026-02-24")

        # Reach rung 3 via silence in CO, then receive refusal -> no second appeal/regulator loop.
        pid2 = _person(self.con, region="CO", name="Pat Example")
        b2 = _broker(self.con, "Silent Broker")
        cid2 = ryd_reply.open_filed(
            self.con, person_id=pid2, broker_id=b2, received_on="2026-01-01", today=date(2026, 1, 2),
        )["case_id"]
        self.con.execute("UPDATE broker_case SET silence_rung = 3 WHERE id = ?", (cid2,))
        ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=pid2, broker_id=b2, case_id=cid2,
            text=REFUSED, today=date(2026, 5, 1),
        )
        q2 = ryd_reply.prepare_next(self.con, today=date(2026, 5, 1), person_id=pid2)
        self.assertIsNone(q2["items"][0]["draft_kind"])
        self.assertEqual(q2["items"][0]["bucket"], "waiting")

    def test_preview_omits_phantom_case_id_and_mark_sent_closes_overdue_clocks(self) -> None:
        pid = _person(self.con, region="CA")
        bid = _broker(self.con)
        ryd.create_law_request(
            self.con, pid, "Example Broker", rights=["delete"],
            received_on="2026-01-05", today=date(2026, 1, 5),
        )
        preview = ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=pid, persist=False)
        self.assertEqual(preview["items"][0]["draft_kind"], "follow_up")
        self.assertIsNone(preview["items"][0]["case_id"])
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM broker_case").fetchone()[0], 0)

        # Overdue clock is closed by mark_sent, and backdated mark_sent before received_on is rejected.
        c = ryd_reply.open_filed(
            self.con, person_id=pid, broker_id=bid, received_on="2026-01-05", today=date(2026, 1, 6),
        )
        self.con.execute(
            "UPDATE clock SET status = 'overdue' WHERE kind = 'legal_response' "
            "AND id NOT IN (SELECT clock_id FROM privacy_request_clock)"
        )
        ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=pid)
        with self.assertRaisesRegex(ValueError, "before receipt date"):
            ryd_reply.mark_sent(self.con, case_id=c["case_id"], today=date(2026, 1, 1))
        ryd_reply.mark_sent(self.con, case_id=c["case_id"], today=date(2026, 2, 20))
        left_overdue = self.con.execute(
            "SELECT COUNT(*) FROM clock WHERE status = 'overdue' "
            "AND id NOT IN (SELECT clock_id FROM privacy_request_clock)"
        ).fetchone()[0]
        self.assertEqual(left_overdue, 0)

    def test_prepare_next_refreshes_stale_draft_and_non_ascii_region_plus_us_territory(self) -> None:
        pid = _person(self.con, region="CA", name="Sam Old")
        bid = _broker(self.con)
        ryd_reply.open_filed(self.con, person_id=pid, broker_id=bid, received_on="2026-01-05", today=date(2026, 1, 6))
        first = ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=pid)
        self.assertIn("Sam Old", first["items"][0]["draft_text"])
        self.con.execute("UPDATE person SET legal_name = 'Sam Updated' WHERE id = ?", (pid,))
        second = ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=pid)
        self.assertIn("Sam Updated", second["items"][0]["draft_text"])
        self.assertNotIn("Sam Old", second["items"][0]["draft_text"])

        # Non-ASCII region does not fold to IN/SC; US territory gets Other US rather than all 5 bullets.
        self.assertIsNone(ryd_reply._state_basis_line("\u0131n", ""))
        pr = ryd_reply.render_draft(
            "regulator", {"broker": "Example Broker", "name": "Sam Example", "region": "PR"}, "basis"
        )
        self.assertIn("Other US:", pr)
        self.assertNotIn("EU/EEA", pr)

        # Malformed received_on raises ValueError, never TypeError.
        with self.assertRaises(ValueError):
            ryd_reply._render_appeal(
                {"region": "CO", "attested_region": "CO", "received_on": "not-a-date", "inbox": "a@example.com"},
                "basis", date(2026, 3, 1),
            )

        # mark_sent rejects a stale follow-up after law-event extended pushes the deadline out.
        req = ryd.create_law_request(
            self.con, pid, "Extended Broker", rights=["delete"],
            received_on="2026-01-05", today=date(2026, 1, 5),
        )
        p_ext = ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=pid)
        ext_item = next(i for i in p_ext["items"] if i["broker"] == "Extended Broker")
        ryd.law_request_event(self.con, req["id"], "extended", "2026-02-01")
        with self.assertRaisesRegex(ValueError, "extended"):
            ryd_reply.mark_sent(self.con, case_id=ext_item["case_id"], today=date(2026, 2, 21))


if __name__ == "__main__":
    unittest.main()
