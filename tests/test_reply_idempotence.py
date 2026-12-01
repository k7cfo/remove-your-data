# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Recording the same message twice is a no-op; future receipt and sent dates are refused."""
from __future__ import annotations

import contextlib
import io
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import test_ryd as support  # noqa: E402
import ryd_reply  # noqa: E402

ryd = support.ryd
REMOVED = "Your data has been removed from our site."


class IdempotenceTests(support.WorkspaceCase):
    def seed(self) -> tuple[int, int]:
        with ryd.connect(self.db, readonly=False) as con:
            pid = support.add_primary(con)
            bid = ryd.broker_id_for(con, "Example Broker")
            con.commit()
        return pid, bid

    def counts(self) -> tuple[int, int]:
        with ryd.connect(self.db, readonly=True) as con:
            return (
                con.execute("SELECT COUNT(*) FROM broker_reply").fetchone()[0],
                con.execute("SELECT COUNT(*) FROM action_log").fetchone()[0],
            )

    def record(self, pid: int, bid: int, text: str, **kw):
        with ryd.connect(self.db, readonly=False) as con:
            out = ryd_reply.record_reply(
                con, workspace=self.workspace, person_id=pid, broker_id=bid, text=text,
                today=date(2026, 3, 1), **kw,
            )
            con.commit()
        return out

    def test_same_message_three_times_adds_one_row(self) -> None:
        pid, bid = self.seed()
        first = self.record(pid, bid, REMOVED)
        after_first = self.counts()
        self.assertNotIn("note", first)
        for _ in range(2):
            again = self.record(pid, bid, REMOVED, case_id=first["case_id"])
            self.assertEqual(again["note"], "already recorded")
            self.assertEqual(again["case_id"], first["case_id"])
            self.assertEqual(again["reply_class"], first["reply_class"])
            self.assertEqual(again["status"], first["status"])
            self.assertEqual(again["evidence_path"], first["evidence_path"])
            self.assertEqual(self.counts(), after_first)
        self.assertIn("note: already recorded", ryd_reply.format_reply(again))

    def test_same_message_without_case_id_is_found_by_broker(self) -> None:
        pid, bid = self.seed()
        self.record(pid, bid, REMOVED)
        before = self.counts()
        again = self.record(pid, bid, REMOVED)
        self.assertEqual(again["note"], "already recorded")
        self.assertEqual(self.counts(), before)

    def test_corrected_received_date_is_not_swallowed_as_a_duplicate(self) -> None:
        pid, bid = self.seed()
        first = self.record(pid, bid, REMOVED, received_on="2026-02-20")
        again = self.record(pid, bid, REMOVED, received_on="2026-02-25")
        self.assertNotEqual(again.get("note"), "already recorded")
        self.assertEqual(again["case_id"], first["case_id"])
        with ryd.connect(self.db, readonly=True) as con:
            got = con.execute("SELECT received_on FROM broker_case WHERE id = ?", (first["case_id"],)).fetchone()[0]
        self.assertEqual(got, "2026-02-25")
        # The same corrected date again is a true duplicate.
        third = self.record(pid, bid, REMOVED, received_on="2026-02-25")
        self.assertEqual(third["note"], "already recorded")

    def test_same_template_after_the_case_changed_is_recorded(self) -> None:
        # Filed, removal claim, recheck finds the listing (reopened), filed again, and the broker
        # sends the same template: that is a new claim, not a duplicate of the first one.
        pid, bid = self.seed()
        template = "Your opt-out is complete. Your profile has been removed."
        with ryd.connect(self.db, readonly=False) as con:
            lid = con.execute(
                "INSERT INTO listing (person_id, broker_id, url, status, created_at_utc, updated_at_utc) "
                "VALUES (?, ?, 'https://example.com/people/sam', 'filed', 'x', 'x')", (pid, bid),
            ).lastrowid
            ryd_reply.open_filed(con, person_id=pid, broker_id=bid, listing_id=lid,
                                 received_on="2026-10-01", today=date(2026, 10, 1))
            first = ryd_reply.record_reply(con, workspace=self.workspace, person_id=pid, broker_id=bid,
                                           listing_id=lid, text=template, today=date(2026, 10, 10))
            ryd_reply.recheck(con, case_id=first["case_id"], outcome="present", today=date(2026, 10, 20))
            ryd_reply.open_filed(con, person_id=pid, broker_id=bid, listing_id=lid,
                                 received_on="2026-10-25", today=date(2026, 10, 25))
            before = con.execute("SELECT COUNT(*) FROM broker_reply").fetchone()[0]
            again = ryd_reply.record_reply(con, workspace=self.workspace, person_id=pid, broker_id=bid,
                                           listing_id=lid, text=template, today=date(2026, 11, 4))
            row = dict(con.execute("SELECT * FROM broker_case WHERE id = ?", (first["case_id"],)).fetchone())
            after = con.execute("SELECT COUNT(*) FROM broker_reply").fetchone()[0]
            # Recorded again straight away, before anything changes the case: now a duplicate.
            third = ryd_reply.record_reply(con, workspace=self.workspace, person_id=pid, broker_id=bid,
                                           listing_id=lid, text=template, today=date(2026, 11, 4))
        self.assertNotIn("note", again)
        self.assertEqual(again["case_id"], first["case_id"])
        self.assertEqual(row["status"], "claimed_removed")
        self.assertEqual(row["recheck_due_on"], "2026-11-11")
        self.assertEqual(after, before + 1)
        self.assertEqual(third["note"], "already recorded")

    def test_only_the_latest_reply_counts_as_a_duplicate(self) -> None:
        pid, bid = self.seed()
        ack = "We have received your request. Reference number 5."
        first = self.record(pid, bid, ack)
        self.record(pid, bid, "We could not find any record of you.", case_id=first["case_id"])
        before = self.counts()
        again = self.record(pid, bid, ack, case_id=first["case_id"])
        self.assertNotIn("note", again)
        self.assertEqual(again["status"], "waiting")
        self.assertEqual(self.counts()[0], before[0] + 1)

    def test_a_different_message_is_still_recorded(self) -> None:
        pid, bid = self.seed()
        first = self.record(pid, bid, REMOVED)
        before = self.counts()
        self.record(pid, bid, "We could not find any record of you.", case_id=first["case_id"])
        self.assertEqual(self.counts()[0], before[0] + 1)


class FutureDateTests(support.WorkspaceCase):
    def cli(self, *argv: str) -> tuple[int, str]:
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = ryd.main([*argv, "--workspace", str(self.workspace)])
        return rc, err.getvalue()

    def test_either_calendar_date_is_never_refused(self) -> None:
        from datetime import datetime, timedelta
        utc_today, local_today = ryd_reply.utcnow().date(), datetime.now().date()
        for today in (utc_today, local_today):
            for day in (utc_today, local_today):
                ryd_reply.check_not_future(day, "date", today)  # must not raise
        with self.assertRaises(ValueError):
            ryd_reply.check_not_future(max(utc_today, local_today) + timedelta(days=2), "date", utc_today)

    def test_receipt_before_on_date_is_refused(self) -> None:
        with ryd.connect(self.db, readonly=False) as con:
            pid = support.add_primary(con)
            bid = ryd.broker_id_for(con, "Example Broker")
            with self.assertRaisesRegex(ValueError, "received date 2026-11-01 is after 0001-01-01"):
                ryd_reply.open_filed(
                    con, person_id=pid, broker_id=bid, received_on="2026-11-01", today=date(1, 1, 1),
                )
            with self.assertRaisesRegex(ValueError, "received date"):
                ryd_reply.record_reply(
                    con, workspace=self.workspace, person_id=pid, broker_id=bid, text=REMOVED,
                    today=date(2026, 3, 1), received_on="2026-03-05",
                )
            # Same day and earlier are fine.
            ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, received_on="2026-03-01", today=date(2026, 3, 1),
            )

    def test_future_on_dates_are_refused_on_the_cli(self) -> None:
        rc, err = self.cli("mark-sent", "--case-id", "1", "--on", "2099-01-01")
        self.assertEqual(rc, 1)
        self.assertIn("sent date 2099-01-01", err)
        rc, err = self.cli("reply", "--case-id", "1", "--text", REMOVED, "--on", "2099-01-01")
        self.assertEqual(rc, 1)
        self.assertIn("--on date 2099-01-01", err)

    def test_future_receipt_is_refused_by_law_commands(self) -> None:
        rc, err = self.cli("law-request", "--person-id", "1", "--controller", "Example Broker",
                           "--received", "2099-01-01")
        self.assertEqual(rc, 1)
        self.assertIn("received date 2099-01-01", err)
        rc, err = self.cli("law-event", "--request-id", "1", "--event", "received", "--date", "2099-01-01")
        self.assertEqual(rc, 1)
        self.assertIn("receipt date 2099-01-01", err)

    def test_next_preview_in_the_future_stays_allowed(self) -> None:
        rc, err = self.cli("next", "--on", "2099-01-01")
        self.assertEqual(rc, 0, err)


if __name__ == "__main__":
    unittest.main()
