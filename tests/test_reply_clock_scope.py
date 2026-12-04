# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Closing a case's clocks never closes a privacy request's legal clocks. Synthetic data only."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from test_reply import _broker, _listing, _person, ryd, ryd_reply

TODAY = date(2026, 3, 10)


class ClockScopeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-clock-scope-")
        self.addCleanup(self.tmp.cleanup)
        self.con = ryd.connect(ryd.init_workspace(Path(self.tmp.name) / "ws"), readonly=False)
        self.addCleanup(self.con.close)
        self.pid = _person(self.con, region="CO")
        self.bid = _broker(self.con, "Acme Data")
        self.lid = _listing(self.con, self.pid, self.bid)

    def clock(self, kind: str) -> int:
        self.con.execute(
            "INSERT INTO clock (person_id, listing_id, broker_id, kind, legal_basis, started_at_utc,"
            " due_at_utc, status, notes) VALUES (?, ?, ?, ?, 'test', '2026-03-01T00:00:00Z',"
            " '2026-04-01T23:59:59Z', 'open', 'case clock')", (self.pid, self.lid, self.bid, kind))
        return int(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])

    def status(self, clock_id: int) -> str:
        return self.con.execute("SELECT status FROM clock WHERE id = ?", (clock_id,)).fetchone()[0]

    def test_recheck_missing_keeps_privacy_request_clocks_open(self) -> None:
        rid = ryd.create_law_request(self.con, self.pid, "Acme Data", rights=["delete", "opt_out"],
                                     today=date(2026, 3, 1), received_on="2026-03-01")["id"]
        request_clocks = [int(r[0]) for r in self.con.execute(
            "SELECT clock_id FROM privacy_request_clock WHERE request_id = ?", (rid,))]
        self.assertTrue(request_clocks)
        case = ryd_reply.open_filed(self.con, person_id=self.pid, broker_id=self.bid,
                                    received_on="2026-03-01", today=date(2026, 3, 2), listing_id=self.lid)
        case_clocks = {kind: self.clock(kind) for kind in ("verify_email", "site_window", "legal_response")}
        ryd_reply.recheck(self.con, case_id=case["case_id"], outcome="missing", today=TODAY)
        for cid in request_clocks:
            self.assertEqual(self.status(cid), "open", "privacy request clock was closed by a recheck")
        for kind, cid in case_clocks.items():
            self.assertEqual(self.status(cid), "done", kind)
        watch = self.con.execute("SELECT COUNT(*) FROM clock WHERE kind = 'relist_90d' AND status = 'open'")
        self.assertEqual(watch.fetchone()[0], 1)

    def test_recheck_missing_spares_another_listings_clocks_at_the_same_broker(self) -> None:
        now = ryd.utc_iso()
        self.con.execute(
            "INSERT INTO listing (person_id, broker_id, url, status, created_at_utc, updated_at_utc)"
            " VALUES (?, ?, 'https://example.com/people/other-listing', 'filed', ?, ?)",
            (self.pid, self.bid, now, now))
        lid2 = int(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])
        case1 = ryd_reply.open_filed(self.con, person_id=self.pid, broker_id=self.bid,
                                     received_on="2026-03-01", today=date(2026, 3, 2), listing_id=self.lid)
        case2 = ryd_reply.open_filed(self.con, person_id=self.pid, broker_id=self.bid,
                                     received_on="2026-03-01", today=date(2026, 3, 2), listing_id=lid2)
        self.assertNotEqual(case1["case_id"], case2["case_id"])
        mine = self.clock("legal_response")
        self.con.execute("INSERT INTO clock (person_id, listing_id, broker_id, kind, legal_basis, started_at_utc,"
                         " due_at_utc, status, notes) VALUES (?, ?, ?, 'legal_response', 'test',"
                         " '2026-03-01T00:00:00Z', '2026-04-01T23:59:59Z', 'open', 'other listing')",
                         (self.pid, lid2, self.bid))
        other = int(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])
        ryd_reply.recheck(self.con, case_id=case1["case_id"], outcome="missing", today=TODAY)
        self.assertEqual(self.status(mine), "done")
        self.assertEqual(self.status(other), "open", "another listing's clock was closed")

    def test_law_event_closed_still_closes_the_request_clocks(self) -> None:
        rid = ryd.create_law_request(self.con, self.pid, "Acme Data", rights=["delete", "opt_out"],
                                     today=date(2026, 3, 1), received_on="2026-03-01")["id"]
        ryd.law_request_event(self.con, rid, "closed", "2026-03-20")
        self.assertEqual({r[0] for r in self.con.execute(
            "SELECT c.status FROM clock c JOIN privacy_request_clock p ON p.clock_id = c.id")}, {"done"})


if __name__ == "__main__":
    unittest.main()
