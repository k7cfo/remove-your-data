# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""The reply loop defaults to the local calendar day, like the law commands. Synthetic people only."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

from test_reply import FIXTURES, _broker, _listing, _person, _cli, ryd, ryd_reply

EAST = "Pacific/Kiritimati"  # UTC+14
WEST = "Pacific/Pago_Pago"  # UTC-11


class _Zone:
    """Run a block under another TZ and put the process back afterwards."""

    def __init__(self, tz: str) -> None:
        self.tz = tz

    def __enter__(self) -> None:
        self.old = os.environ.get("TZ")
        os.environ["TZ"] = self.tz
        time.tzset()

    def __exit__(self, *_exc: object) -> None:
        if self.old is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old
        time.tzset()


@unittest.skipUnless(hasattr(time, "tzset"), "needs time.tzset")
class LocalTodayTests(unittest.TestCase):
    def test_default_follows_the_local_day_not_utc(self) -> None:
        with _Zone(EAST):
            east = ryd_reply.local_today()
            self.assertEqual(east, ryd.local_today())
            self.assertEqual(east, date.fromtimestamp(time.time()))
        with _Zone(WEST):
            west = ryd_reply.local_today()
            self.assertEqual(west, ryd.local_today())
        # 25 hours apart, so the two zones can never share a calendar day.
        self.assertGreater(east, west)

    def test_utc_clock_is_kept_for_stored_timestamps(self) -> None:
        stamp = ryd_reply.utc_iso(datetime(2026, 3, 1, 23, 30, tzinfo=timezone.utc))
        self.assertEqual(stamp, "2026-03-01T23:30:00Z")
        self.assertEqual(ryd_reply.utcnow().tzinfo, timezone.utc)

    def test_default_today_is_the_local_date(self) -> None:
        self.assertEqual(ryd_reply.default_today(), ryd_reply.local_today())
        with mock.patch.object(ryd_reply, "local_today", return_value=date(2026, 3, 4)):
            self.assertEqual(ryd_reply.default_today(), date(2026, 3, 4))

    def test_module_fallbacks_use_local_today(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="ryd-today-")
        self.addCleanup(tmp.cleanup)
        ws = Path(tmp.name) / "ws"
        db = ryd.init_workspace(ws)
        with ryd.connect(db, readonly=False) as con:
            pid = _person(con)
            bid = _broker(con)
            _listing(con, pid, bid)
            ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05", today=date(2026, 1, 6))
            with mock.patch.object(ryd_reply, "local_today", return_value=date(2026, 2, 20)):
                queue = ryd_reply.build_queue(con, person_id=pid)
                prepared = ryd_reply.prepare_next(con, person_id=pid)
                sent = ryd_reply.mark_sent(con, case_id=1)
                reply = ryd_reply.record_reply(
                    con, workspace=ws, person_id=pid, broker_id=bid,
                    text=(FIXTURES / "acknowledged.txt").read_text(encoding="utf-8"),
                )
            self.assertEqual(queue["as_of"], "2026-02-20")
            self.assertEqual(prepared["as_of"], "2026-02-20")
            self.assertEqual(queue["groups"]["overdue"][0]["due_on"], "2026-02-19")
            self.assertEqual(sent["due_on"], "2026-04-06")
            self.assertIn("2026-02-20", sent["due_basis"])

    def test_cli_commands_default_to_local_today(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="ryd-today-")
        self.addCleanup(tmp.cleanup)
        ws = Path(tmp.name) / "ws"
        db = ryd.init_workspace(ws)
        with ryd.connect(db, readonly=False) as con:
            pid = _person(con)
            bid = _broker(con)
            _listing(con, pid, bid)
            ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05", today=date(2026, 1, 6))
            con.commit()
        with mock.patch.object(ryd_reply, "local_today", return_value=date(2026, 2, 19)):
            rc, out, _err = _cli("next", "--workspace", str(ws))
            self.assertEqual(rc, 0)
            self.assertIn("as of 2026-02-19", out)
            self.assertIn("Waiting on broker (1)", out)  # due today is not overdue
        with mock.patch.object(ryd_reply, "local_today", return_value=date(2026, 2, 20)):
            rc, out, _err = _cli("next", "--workspace", str(ws))
            self.assertEqual(rc, 0)
            self.assertIn("as of 2026-02-20", out)
            self.assertIn("Overdue (1)", out)
            rc, out, _err = _cli("mark-sent", "--workspace", str(ws), "--case-id", "1")
            self.assertEqual(rc, 0)
            self.assertIn("next due 2026-04-06", out)
            rc, out, _err = _cli(
                "reply", "--workspace", str(ws), "--person-id", str(pid), "--broker", "Example Broker",
                "--text", "We have received your request.", "--json",
            )
            self.assertEqual(rc, 0)
            rc, out, _err = _cli("recheck", "--workspace", str(ws), "--case-id", "1", "--outcome", "present")
            self.assertEqual(rc, 0)

    def test_recap_and_report_queue_use_the_same_local_day_as_next(self) -> None:
        # Pick a zone whose calendar day differs from the UTC day right now, then put the case's
        # due date on the earlier of the two: one clock calls it overdue and the other does not.
        tmp = tempfile.TemporaryDirectory(prefix="ryd-today-")
        self.addCleanup(tmp.cleanup)
        ws = Path(tmp.name) / "ws"
        db = ryd.init_workspace(ws)
        for zone in (EAST, WEST):
            with _Zone(zone):
                local, utc = date.today(), datetime.now(timezone.utc).date()
                if local != utc:
                    break
        self.assertNotEqual(local, utc)
        due = min(local, utc)
        anchor = date.fromordinal(due.toordinal() - 45)
        with ryd.connect(db, readonly=False) as con:
            pid = _person(con)
            bid = _broker(con)
            out = ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05",
                                       today=date(2026, 1, 6))
            # An escalation wait counts from its own anchor, so the due date does not depend on a pack.
            con.execute(
                "UPDATE broker_case SET silence_rung = 1, wait_anchor = ?, wait_days = 45, "
                "wait_day_type = 'calendar' WHERE id = ?", (anchor.isoformat(), out["case_id"]),
            )
            con.commit()
        expected = 1 if local > due else 0
        with _Zone(zone):
            self.assertEqual(date.today(), local)
            with ryd.connect(db, readonly=True) as con:
                report_queue = ryd.load_report(con, pid)["queue"]
            rc, recap, _err = _cli("recap", "--workspace", str(ws), "--json")
            self.assertEqual(rc, 0)
            rc, nxt, _err = _cli("next", "--workspace", str(ws), "--json")
            self.assertEqual(rc, 0)
        recap_counts = json.loads(recap)["next_counts"]
        next_queue = json.loads(nxt)
        self.assertEqual(report_queue["as_of"], local.isoformat())
        self.assertEqual(next_queue["as_of"], local.isoformat())
        self.assertEqual(report_queue["counts"]["overdue"], expected)
        self.assertEqual(next_queue["counts"]["overdue"], expected)
        self.assertEqual(recap_counts["overdue"], expected)


if __name__ == "__main__":
    unittest.main()
