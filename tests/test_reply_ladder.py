# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Reply queue after mark-sent: real due dates, closed clocks, verified drafts. Synthetic people only."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from test_reply import FIXTURES, _broker, _listing, _person, ryd, ryd_reply, ryd_laws  # noqa: F401


class LadderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-ladder-")
        self.ws = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.ws)
        self.con = ryd.connect(self.db, readonly=False)
        self.pid = _person(self.con)
        self.bid = _broker(self.con)
        self.lid = _listing(self.con, self.pid, self.bid)
        self.con.commit()

    def tearDown(self) -> None:
        self.con.close()
        self.tmp.cleanup()

    def acknowledged_and_sent(self, rights: list[str] | None = None) -> dict:
        ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=self.pid, broker_id=self.bid, listing_id=self.lid,
            text="We have received your request.", today=date(2026, 1, 20), received_on="2026-01-05",
        )
        prepared = ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=self.pid)
        self.assertEqual(prepared["items"][0]["draft_kind"], "follow_up")
        sent = ryd_reply.mark_sent(self.con, case_id=1, today=date(2026, 3, 1))
        self.con.commit()
        return sent

    def test_waiting_row_keeps_the_real_escalation_date_after_mark_sent(self) -> None:
        self.acknowledged_and_sent()
        queue = ryd_reply.build_queue(self.con, today=date(2026, 3, 10))
        item = queue["groups"]["waiting"][0]
        self.assertEqual(item["due_on"], "2026-04-15")
        self.assertEqual(item["due_in"], "in 36d")
        self.assertNotIn("..", item["due_basis"])
        self.assertNotIn("Operational reminder", item["due_basis"])
        self.assertNotIn("pack response length", item["due_basis"])

    def test_regulator_step_sent_has_no_due_date(self) -> None:
        self.acknowledged_and_sent()
        for day in ("2026-04-20", "2026-06-20"):
            ryd_reply.prepare_next(self.con, today=date.fromisoformat(day), person_id=self.pid)
            out = ryd_reply.mark_sent(self.con, case_id=1, today=date.fromisoformat(day))
        self.assertEqual(out["step"], "regulator")
        self.assertIsNone(out["due_on"])
        self.assertEqual(out["due_basis"], "regulator step recorded as sent by the person")
        item = ryd_reply.build_queue(self.con, today=date(2027, 1, 1))["groups"]["waiting"][0]
        self.assertIsNone(item["due_on"])
        self.assertEqual(item["due_in"], "-")
        self.assertEqual(item["due_basis"], "regulator step recorded as sent by the person")

    def test_mark_sent_closes_superseded_clocks(self) -> None:
        self.acknowledged_and_sent()
        for day in ("2026-04-20", "2026-06-20"):
            ryd_reply.prepare_next(self.con, today=date.fromisoformat(day), person_id=self.pid)
            ryd_reply.mark_sent(self.con, case_id=1, today=date.fromisoformat(day))
        self.con.commit()
        rows = self.con.execute("SELECT status FROM clock WHERE kind = 'site_window' ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in rows], ["done", "done"])
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM v_open_clocks").fetchone()[0], 0)

    def test_mark_sent_leaves_a_privacy_requests_statutory_clock_open(self) -> None:
        ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=self.pid, broker_id=self.bid, listing_id=self.lid,
            text="We have received your request.", today=date(2026, 1, 20), received_on="2026-01-05",
        )
        self.con.execute(
            "INSERT INTO privacy_request (person_id, broker_id, region, pack_id, pack_version, universal,"
            " selection_reason, rights, sender, template_id, rendered_text, rendered_sha256, assumptions,"
            " created_at_utc) VALUES (?, ?, 'CA', 'p', '1', 0, 'r', '[]', 's', 't', 'x', 'h', 'a', '2026')",
            (self.pid, self.bid),
        )
        clock_id = self.con.execute(
            "INSERT INTO clock (person_id, listing_id, broker_id, kind, legal_basis, started_at_utc,"
            " due_at_utc, status) VALUES (?, ?, ?, 'legal_response', 'statute', '2026-01-05T00:00:00Z',"
            " '2026-02-19T23:59:59Z', 'open')",
            (self.pid, self.lid, self.bid),
        ).lastrowid
        self.con.execute("INSERT INTO privacy_request_clock VALUES (1, ?, 'response')", (clock_id,))
        self.con.commit()
        ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=self.pid)
        ryd_reply.mark_sent(self.con, case_id=1, today=date(2026, 3, 1))
        self.con.commit()
        status = self.con.execute("SELECT status FROM clock WHERE id = ?", (clock_id,)).fetchone()[0]
        self.assertEqual(status, "open")

    def test_mark_sent_refuses_a_draft_that_no_longer_matches_its_hash(self) -> None:
        ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=self.pid, broker_id=self.bid, listing_id=self.lid,
            text="We have received your request.", today=date(2026, 1, 20), received_on="2026-01-05",
        )
        ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=self.pid)
        self.con.execute("UPDATE broker_case SET draft_text = draft_text || 'edited' WHERE id = 1")
        with self.assertRaises(ValueError) as ctx:
            ryd_reply.mark_sent(self.con, case_id=1, today=date(2026, 3, 1))
        self.assertIn("hash", str(ctx.exception))
        self.assertEqual(self.con.execute("SELECT silence_rung FROM broker_case WHERE id = 1").fetchone()[0], 0)

    def test_mark_sent_logs_the_draft_hash(self) -> None:
        self.acknowledged_and_sent()
        sha = self.con.execute("SELECT draft_sha256 FROM broker_case WHERE id = 1").fetchone()[0]
        result = self.con.execute("SELECT result FROM action_log WHERE action = 'mark_sent'").fetchone()[0]
        self.assertEqual(result, f"follow_up sha256={sha}")

    def test_opt_out_only_basis_does_not_claim_the_pack_response_length(self) -> None:
        ryd_reply.open_filed(
            self.con, person_id=self.pid, broker_id=self.bid, received_on="2026-01-02",
            today=date(2026, 1, 3), rights=["opt_out"],
        )
        ryd_reply.prepare_next(self.con, today=date(2026, 2, 1), person_id=self.pid)
        sent = ryd_reply.mark_sent(self.con, case_id=1, today=date(2026, 2, 2))
        self.assertIn("15 business days", sent["due_basis"])
        self.assertNotIn("response length", sent["due_basis"])

    def refuse(self, region: str, name: str) -> tuple[dict, dict]:
        pid = _person(self.con, region=region, name=name)
        bid = _broker(self.con, f"Refuser {region}")
        out = ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=pid, broker_id=bid,
            text=(FIXTURES / "refused.txt").read_text(encoding="utf-8"),
            today=date(2026, 3, 1), received_on="2026-01-05",
        )
        prepared = ryd_reply.prepare_next(self.con, today=date(2026, 3, 1), person_id=pid)
        return out, prepared["groups"]["needs_you"][0]

    def test_refused_case_drops_the_original_response_deadline(self) -> None:
        _out, appeal = self.refuse("OR", "Olive Example")
        self.assertEqual(appeal["draft_kind"], "appeal")
        self.assertIsNone(appeal["due_on"])
        self.assertEqual(appeal["due_in"], "-")
        self.assertIn("no statutory appeal deadline is computed", appeal["due_basis"])
        _out, plain = self.refuse("CA", "Cal Example")
        self.assertIsNone(plain["draft_kind"])
        self.assertIsNone(plain["due_on"])

    def test_refused_guidance_depends_on_whether_an_appeal_exists(self) -> None:
        out_or, _item = self.refuse("OR", "Olive Example")
        out_ca, _item = self.refuse("CA", "Cal Example")
        self.assertIn("Do not send a new letter until the person approves a draft.", out_or["guidance"])
        self.assertNotIn("Do not send a new letter until the person approves a draft.", out_ca["guidance"])
        self.assertTrue(any("No appeal is available in this pack" in g for g in out_ca["guidance"]))
        self.assertTrue(any("regulator complaint" in g for g in out_ca["guidance"]))

    def test_mark_sent_on_a_listing_less_case_spares_other_listings_clocks(self) -> None:
        for listing in (self.lid, None):
            ryd_reply.open_filed(
                self.con, person_id=self.pid, broker_id=self.bid, received_on="2026-01-02",
                today=date(2026, 1, 3), listing_id=listing,
            )
        ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=self.pid)
        before = self.con.execute(
            "SELECT id FROM clock WHERE listing_id = ? AND status = 'open'", (self.lid,)).fetchall()
        self.assertTrue(before)
        ryd_reply.mark_sent(self.con, case_id=2, today=date(2026, 2, 21))
        after = self.con.execute(
            "SELECT id FROM clock WHERE listing_id = ? AND status = 'open'", (self.lid,)).fetchall()
        self.assertEqual([tuple(r) for r in after], [tuple(r) for r in before])
        self.assertEqual(self.con.execute(
            "SELECT COUNT(*) FROM clock WHERE listing_id IS NULL AND status = 'done'").fetchone()[0], 1)

    def test_next_regenerates_a_draft_whose_hash_no_longer_matches(self) -> None:
        ryd_reply.record_reply(
            self.con, workspace=self.ws, person_id=self.pid, broker_id=self.bid, listing_id=self.lid,
            text="We have received your request.", today=date(2026, 1, 20), received_on="2026-01-05",
        )
        ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=self.pid)
        self.con.execute("UPDATE broker_case SET draft_text = draft_text || 'edited' WHERE id = 1")
        with self.assertRaises(ValueError):
            ryd_reply.mark_sent(self.con, case_id=1, today=date(2026, 3, 1))
        queue = ryd_reply.prepare_next(self.con, today=date(2026, 2, 20), person_id=self.pid)
        self.assertNotIn("edited", queue["items"][0]["draft_text"])
        sent = ryd_reply.mark_sent(self.con, case_id=1, today=date(2026, 3, 1))
        self.assertEqual(sent["status"], "sent")


if __name__ == "__main__":
    unittest.main()
