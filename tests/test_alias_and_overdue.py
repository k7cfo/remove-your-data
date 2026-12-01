# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Email alias dedupe across roster people and overdue clocks in `next`. Synthetic data only."""
from __future__ import annotations

import importlib.util
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
SPEC = importlib.util.spec_from_file_location("ryd", REPO / "scripts" / "ryd.py")
assert SPEC and SPEC.loader
ryd = importlib.util.module_from_spec(SPEC)
sys.modules["ryd"] = ryd
SPEC.loader.exec_module(ryd)
import ryd_reply  # noqa: E402


def _person(con: sqlite3.Connection, name: str, relationship: str = "other") -> int:
    con.execute(
        """
        INSERT INTO person (
          legal_name, residency_country, residency_region, timezone,
          relationship, consent_basis, active, drop_filed, intake_complete, created_at_utc
        ) VALUES (?, 'US', 'CO', 'UTC', ?, 'authorized_agent', 1, 0, 1, ?)
        """,
        (name, relationship, ryd.utc_iso()),
    )
    return int(con.execute("SELECT last_insert_rowid()").fetchone()[0])


class WorkspaceCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-alias-")
        self.db = ryd.init_workspace(Path(self.tmp.name) / "ws")

    def tearDown(self) -> None:
        self.tmp.cleanup()


class EmailDedupeTests(WorkspaceCase):
    def test_dedupe_key(self) -> None:
        key = ryd.email_dedupe_key
        self.assertEqual(key("Jane.Public+a@Gmail.com"), "janepublic@gmail.com")
        self.assertEqual(key("janepublic@googlemail.com"), "janepublic@gmail.com")
        self.assertEqual(key("jane.public+x@example.com"), "jane.public@example.com")
        self.assertNotEqual(key("jane.public@example.com"), key("janepublic@example.com"))

    def test_gmail_alias_on_another_person_is_refused(self) -> None:
        with ryd.connect(self.db, readonly=False) as con:
            p2, p3 = _person(con, "Pat Example"), _person(con, "Lee Example")
            ryd.add_identifier(con, p2, "email", "janepublic@gmail.com")
            with self.assertRaises(ValueError):
                ryd.add_identifier(con, p3, "email", "jane.public+a@gmail.com")
            ryd.add_identifier(con, p3, "email", "lee.example@example.com")
            row = con.execute(
                "SELECT normalized FROM identifier WHERE person_id = ? AND kind = 'email'", (p2,)
            ).fetchone()
        self.assertEqual(row[0], "janepublic@gmail.com")

    def test_same_person_and_dotted_non_gmail_are_allowed(self) -> None:
        with ryd.connect(self.db, readonly=False) as con:
            p2, p3 = _person(con, "Pat Example"), _person(con, "Lee Example")
            ryd.add_identifier(con, p2, "email", "pat@gmail.com")
            ryd.add_identifier(con, p2, "email", "pat+news@gmail.com")
            ryd.add_identifier(con, p2, "email", "a.b@example.com")
            ryd.add_identifier(con, p3, "email", "ab@example.com")


class NextOverdueClockTests(WorkspaceCase):
    def test_overdue_clock_is_mentioned_and_header_says_cases(self) -> None:
        with ryd.connect(self.db, readonly=False) as con:
            pid = _person(con, "Pat Example")
            for kind in ("site_window", "rescan"):
                con.execute(
                    "INSERT INTO clock (person_id, kind, started_at_utc, due_at_utc, status) "
                    "VALUES (?, ?, '2026-01-01T00:00:00Z', '2026-01-08T00:00:00Z', 'open')",
                    (pid, kind),
                )
            con.execute(
                "INSERT INTO clock (person_id, kind, started_at_utc, due_at_utc, status) "
                "VALUES (?, 'relist_90d', '2026-01-01T00:00:00Z', '2026-04-01T00:00:00Z', 'open')",
                (pid,),
            )
            queue = ryd_reply.prepare_next(con, today=date(2026, 1, 30), person_id=pid)
            con.commit()
        self.assertEqual(queue["overdue_clocks"], 2)
        self.assertEqual(queue["counts"], {"needs_you": 0, "waiting": 0, "overdue": 0, "gone": 0})
        text = ryd_reply.format_queue(queue)
        self.assertIn("0 overdue cases", text)
        self.assertIn("2 past-due clocks in the ledger (see ryd.py recap)", text)
        self.assertNotIn("not tied to a reply case", text)

    def test_no_clock_line_when_nothing_is_overdue(self) -> None:
        with ryd.connect(self.db, readonly=False) as con:
            _person(con, "Pat Example")
            queue = ryd_reply.prepare_next(con, today=date(2026, 1, 30))
        self.assertEqual(queue["overdue_clocks"], 0)
        self.assertNotIn("past-due clock", ryd_reply.format_queue(queue))

    def test_plurals_are_grammatical(self) -> None:
        def render(cases: int, clocks: int) -> str:
            queue = {"as_of": "2026-01-30", "counts": {"needs_you": 0, "waiting": 0, "overdue": cases, "gone": 0},
                     "groups": {k: [] for k in ryd_reply.BUCKETS}, "overdue_clocks": clocks}
            return ryd_reply.format_queue(queue)

        one, many = render(1, 1), render(2, 2)
        self.assertIn("1 overdue case,", one)
        self.assertNotIn("1 overdue cases", one)
        self.assertIn("1 past-due clock in the ledger (see ryd.py recap)", one)
        self.assertIn("2 overdue cases,", many)
        self.assertIn("2 past-due clocks in the ledger", many)


if __name__ == "__main__":
    unittest.main()
