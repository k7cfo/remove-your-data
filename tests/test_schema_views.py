# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""v_open_clocks overdue flag and per-person indexes. Synthetic data only."""
from __future__ import annotations

import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

import test_ryd as support

ryd = support.ryd


class SchemaViewTests(support.WorkspaceCase):
    def add_clock(self, con: sqlite3.Connection, pid: int, due: str, status: str = "open") -> int:
        con.execute(
            "INSERT INTO clock (person_id, kind, started_at_utc, due_at_utc, status) "
            "VALUES (?, 'rescan', '2019-12-01T00:00:00Z', ?, ?)",
            (pid, due, status),
        )
        return int(con.execute("SELECT last_insert_rowid()").fetchone()[0])

    def test_open_clocks_flags_overdue_without_a_status_change(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            past = self.add_clock(con, pid, "2020-01-02T00:00:00Z")
            future = self.add_clock(con, pid, "2999-01-01T00:00:00Z")
            self.add_clock(con, pid, "2020-01-02T00:00:00Z", status="done")
            con.commit()
            rows = {r["id"]: r for r in con.execute("SELECT * FROM v_open_clocks")}
        self.assertEqual(set(rows), {past, future})
        self.assertEqual(rows[past]["is_overdue"], 1)
        self.assertEqual(rows[future]["is_overdue"], 0)
        self.assertEqual(rows[past]["status"], "open")
        self.assertEqual(rows[past]["started_at_utc"], "2019-12-01T00:00:00Z")
        self.assertIn("listing_id", rows[past].keys())

    def test_overdue_flag_honours_utc_offsets_and_survives_bad_dates(self) -> None:
        now = datetime.now(timezone.utc).replace(microsecond=0)
        minus5, plus5 = timezone(timedelta(hours=-5)), timezone(timedelta(hours=5))
        # As strings these sort the wrong way round against a "...Z" now; as instants they do not.
        future = (now + timedelta(hours=2)).astimezone(minus5).isoformat()  # e.g. ...T07:00:00-05:00
        past = (now - timedelta(hours=2)).astimezone(plus5).isoformat()     # e.g. ...T15:00:00+05:00
        with self.connect() as con:
            pid = support.add_primary(con)
            ids = {
                "future": self.add_clock(con, pid, future),
                "past": self.add_clock(con, pid, past),
                "garbage": self.add_clock(con, pid, "not a date"),
            }
            con.commit()
            rows = {r["id"]: r for r in con.execute("SELECT * FROM v_open_clocks")}
        self.assertEqual(ryd.parse_utc(future) > now, True)
        self.assertEqual(rows[ids["future"]]["is_overdue"], 0, future)
        self.assertEqual(rows[ids["past"]]["is_overdue"], 1, past)
        self.assertEqual(rows[ids["garbage"]]["is_overdue"], 0)

    def test_indexes_serve_the_per_person_lookups(self) -> None:
        cases = (
            ("SELECT * FROM clock WHERE person_id = 1 ORDER BY due_at_utc", "idx_clock_person"),
            ("SELECT * FROM email_event WHERE person_id = 1 ORDER BY received_at_utc", "idx_email_event_person"),
            ("SELECT * FROM action_log WHERE person_id = 1 ORDER BY occurred_at_utc", "idx_action_person"),
            ("SELECT * FROM leftover WHERE listing_id = 1 AND open = 1", "idx_leftover_open"),
        )
        with self.connect() as con:
            for sql, index in cases:
                with self.subTest(index=index):
                    plan = " ".join(r[3] for r in con.execute("EXPLAIN QUERY PLAN " + sql))
                    self.assertIn(index, plan)
                    self.assertNotIn("TEMP B-TREE", plan)

    def test_upgrade_from_old_view_adds_columns_and_is_idempotent(self) -> None:
        with self.connect() as con:
            con.execute("DROP VIEW v_open_clocks")
            for name in ("idx_clock_person", "idx_email_event_person", "idx_action_person", "idx_leftover_open"):
                con.execute(f"DROP INDEX {name}")
            con.execute(
                "CREATE VIEW v_open_clocks AS SELECT c.id, c.status, c.person_id FROM clock c "
                "WHERE c.status IN ('open', 'overdue')"
            )
            con.commit()
            ryd.migrate(con)
            ryd.migrate(con)
            cols = [r[1] for r in con.execute("PRAGMA table_info(v_open_clocks)")]
            idx = {r[1] for r in con.execute("PRAGMA index_list(clock)")}
        self.assertIn("is_overdue", cols)
        self.assertIn("started_at_utc", cols)
        self.assertIn("idx_clock_person", idx)

    def test_migrate_twice_is_a_noop_on_the_schema(self) -> None:
        with self.connect() as con:
            before = con.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
            ryd.migrate(con)
            ryd.migrate(con)
            after = con.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()
        self.assertEqual([tuple(r) for r in before], [tuple(r) for r in after])


if __name__ == "__main__":
    unittest.main()
