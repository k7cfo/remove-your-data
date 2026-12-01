# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""law-event ordering: no events after closure, no second closure, no dates before receipt. Synthetic data only."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

import test_laws as base

ryd, PACKS = base.ryd, base.PACKS


class EventOrderCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-event-order-")
        self.addCleanup(self.tmp.cleanup)
        self.db = ryd.init_workspace(Path(self.tmp.name) / "ws")
        self.con = ryd.connect(self.db, readonly=False)
        self.addCleanup(self.con.close)
        self.con.execute(
            "INSERT INTO person (legal_name, residency_country, residency_region, relationship,"
            " consent_basis, active, intake_complete, created_at_utc) VALUES ('Demo Person', 'US', 'CO', 'self',"
            " 'self', 1, 1, ?)", (ryd.utc_iso(),))
        self.pid = int(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])
        ryd.record_attestation(self.con, self.pid, "CO", "2026-10-01")

    def request(self, **kw) -> int:
        return ryd.create_law_request(self.con, self.pid, "Example Data Co", rights=["delete", "opt_out"],
                                      today=date(2026, 10, 29), packs=PACKS, **kw)["id"]

    def event(self, rid: int, event: str, on: str):
        return ryd.law_request_event(self.con, rid, event, on, packs=PACKS)

    def closed_on(self, rid: int):
        return self.con.execute("SELECT closed_on FROM privacy_request WHERE id = ?", (rid,)).fetchone()[0]

    def test_receipt_after_closure_does_not_reopen_a_clock(self) -> None:
        rid = self.request()
        self.event(rid, "closed", "2026-11-01")
        with self.assertRaisesRegex(ValueError, "closed on 2026-11-01"):
            self.event(rid, "received", "2026-11-02")
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM clock").fetchone()[0], 0)
        self.assertIsNone(self.con.execute(
            "SELECT received_on FROM privacy_request WHERE id = ?", (rid,)).fetchone()[0])

    def test_second_closure_keeps_the_first_date(self) -> None:
        rid = self.request(received_on="2026-11-02")
        self.event(rid, "closed", "2026-11-20")
        with self.assertRaisesRegex(ValueError, "closed on 2026-11-20"):
            self.event(rid, "closed", "2027-03-09")
        self.assertEqual(self.closed_on(rid), "2026-11-20")

    def test_extension_after_closure_opens_no_clock(self) -> None:
        rid = self.request(received_on="2026-11-02")
        self.event(rid, "closed", "2026-11-20")
        with self.assertRaisesRegex(ValueError, "closed on 2026-11-20"):
            self.event(rid, "extended", "2026-11-21")
        self.assertEqual(self.con.execute(
            "SELECT COUNT(*) FROM clock WHERE status IN ('open', 'overdue')").fetchone()[0], 0)
        self.assertIsNone(self.con.execute(
            "SELECT extended_on FROM privacy_request WHERE id = ?", (rid,)).fetchone()[0])

    def test_closure_before_receipt_is_refused(self) -> None:
        rid = self.request(received_on="2026-11-02")
        with self.assertRaisesRegex(ValueError, "earlier than the receipt date"):
            self.event(rid, "closed", "2026-10-01")
        self.assertIsNone(self.closed_on(rid))
        self.assertEqual({r[0] for r in self.con.execute("SELECT status FROM clock")}, {"open"})

    def test_extension_before_receipt_is_refused(self) -> None:
        rid = self.request(received_on="2026-11-02")
        with self.assertRaisesRegex(ValueError, "earlier than the receipt date"):
            self.event(rid, "extended", "2026-01-01")
        self.assertIsNone(self.con.execute(
            "SELECT extended_on FROM privacy_request WHERE id = ?", (rid,)).fetchone()[0])

    def test_same_day_events_and_normal_close_still_work(self) -> None:
        rid = self.request(received_on="2026-11-02")
        self.event(rid, "extended", "2026-11-02")
        self.event(rid, "closed", "2026-11-02")
        self.assertEqual(self.closed_on(rid), "2026-11-02")


if __name__ == "__main__":
    unittest.main()
