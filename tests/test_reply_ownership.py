# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Reply ownership checks: a listing or privacy request must belong to the person and broker. Synthetic data only."""
from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import date
from pathlib import Path

from test_reply import _broker, _listing, _person, ryd, ryd_reply


def _beta_listing(con: sqlite3.Connection, person_id: int, broker_id: int) -> int:
    now = ryd.utc_iso()
    con.execute(
        "INSERT INTO listing (person_id, broker_id, url, status, created_at_utc, updated_at_utc) "
        "VALUES (?, ?, 'https://beta.example.com/people/sam', 'filed', ?, ?)",
        (person_id, broker_id, now, now),
    )
    return int(con.execute("SELECT last_insert_rowid()").fetchone()[0])

TODAY = date(2026, 3, 2)
TEXT = "We have received your request."


class OwnershipTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-own-")
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.ws)
        self.con = ryd.connect(self.db, readonly=False)
        self.addCleanup(self.con.close)
        self.pid = _person(self.con)
        self.acme = _broker(self.con, "Acme Data")
        self.beta = _broker(self.con, "Beta Data")
        self.l_acme = _listing(self.con, self.pid, self.acme)
        self.l_beta = _beta_listing(self.con, self.pid, self.beta)

    def cases(self) -> int:
        return int(self.con.execute("SELECT COUNT(*) FROM broker_case").fetchone()[0])

    def reply(self, **kw):
        args = dict(workspace=self.ws, person_id=self.pid, broker_id=self.acme, text=TEXT,
                    today=TODAY, received_on="2026-03-01")
        args.update(kw)
        return ryd_reply.record_reply(self.con, **args)

    def test_reply_refuses_another_brokers_listing(self) -> None:
        with self.assertRaisesRegex(ValueError, "different broker"):
            self.reply(listing_id=self.l_beta)
        self.assertEqual(self.cases(), 0)

    def test_filed_refuses_another_brokers_listing(self) -> None:
        with self.assertRaisesRegex(ValueError, "different broker"):
            ryd_reply.open_filed(self.con, person_id=self.pid, broker_id=self.acme,
                                 received_on="2026-03-01", today=TODAY, listing_id=self.l_beta)
        self.assertEqual(self.cases(), 0)

    def test_reply_refuses_another_persons_listing(self) -> None:
        other = _person(self.con, name="Alex Example")
        theirs = _listing(self.con, other, self.acme)
        with self.assertRaises(ValueError):
            self.reply(listing_id=theirs)

    def test_own_listing_still_works(self) -> None:
        out = self.reply(listing_id=self.l_acme)
        self.assertEqual(self.con.execute(
            "SELECT listing_id FROM broker_case WHERE id = ?", (out["case_id"],)).fetchone()[0], self.l_acme)

    def test_reply_refuses_another_persons_or_brokers_request(self) -> None:
        other = _person(self.con, name="Alex Example")
        theirs = ryd.create_law_request(self.con, other, "Acme Data", rights=["delete"], today=TODAY,
                                        received_on="2026-03-01", force_universal=True)["id"]
        with self.assertRaisesRegex(ValueError, "different person"):
            self.reply(request_id=theirs)
        mine = ryd.create_law_request(self.con, self.pid, "Beta Data", rights=["delete"], today=TODAY,
                                      received_on="2026-03-01", force_universal=True)["id"]
        with self.assertRaisesRegex(ValueError, "different broker"):
            self.reply(request_id=mine)
        self.assertEqual(self.cases(), 0)


class NextOrderTests(unittest.TestCase):
    def test_items_order_does_not_change_between_runs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-order-") as tmp:
            con = ryd.connect(ryd.init_workspace(Path(tmp) / "ws"), readonly=False)
            try:
                pid = _person(con)
                _broker(con, "Acme Data")
                for universal in (True, False):
                    ryd.create_law_request(con, pid, "Acme Data", rights=["delete", "opt_out"],
                                           today=date(2026, 3, 1), received_on="2026-03-01",
                                           force_universal=universal)
                con.commit()
                runs = []
                for _ in range(3):
                    queue = ryd_reply.prepare_next(con, today=date(2026, 6, 2))
                    con.commit()
                    runs.append([(i["due_on"], i["bucket"], i["action"]) for i in queue["items"]])
                runs.append([(i["due_on"], i["bucket"], i["action"])
                             for i in ryd_reply.build_queue(con, today=date(2026, 6, 2))["items"]])
            finally:
                con.close()
        self.assertEqual(len(runs[0]), 2)
        for later in runs[1:]:
            self.assertEqual(later, runs[0])


if __name__ == "__main__":
    unittest.main()
