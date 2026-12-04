# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""migrate() never leaves a view missing for a concurrent reader. Synthetic data only."""
from __future__ import annotations

import sqlite3
import threading
import unittest

import test_ryd as support

ryd = support.ryd
VIEWS = ("v_open_clocks", "v_evidence_chronology")
ROUNDS = 300
STALE_ROUNDS = 60


def _stored(con: sqlite3.Connection, name: str) -> str:
    return con.execute("SELECT sql FROM sqlite_master WHERE name = ?", (name,)).fetchone()[0]


class MigrateViewTests(support.WorkspaceCase):
    def test_schema_views_found(self) -> None:
        views = ryd.schema_views(ryd.SCHEMA.read_text(encoding="utf-8"))
        for name in VIEWS:
            self.assertIn(name, views)
            self.assertTrue(views[name].rstrip().endswith(";"))

    def test_up_to_date_migrate_is_read_only(self) -> None:
        con = self.connect()
        try:
            ryd.migrate(con)
            before = _stored(con, "v_open_clocks")
        finally:
            con.close()
        reader = self.connect()
        writer = self.connect()
        try:
            seen = reader.execute("PRAGMA data_version").fetchone()[0]
            for _ in range(5):
                ryd.migrate(writer)
                self.assertFalse(writer.in_transaction)
            self.assertEqual(reader.execute("PRAGMA data_version").fetchone()[0], seen)
            self.assertEqual(_stored(reader, "v_open_clocks"), before)
        finally:
            reader.close()
            writer.close()

    def test_stale_view_is_rewritten(self) -> None:
        con = self.connect()
        try:
            con.execute("DROP VIEW v_open_clocks")
            con.execute("CREATE VIEW v_open_clocks AS SELECT 1 AS id")
            con.commit()
            ryd.migrate(con)
            cols = [r[1] for r in con.execute("PRAGMA table_info(v_open_clocks)")]
            self.assertIn("due_at_utc", cols)
            self.assertFalse(con.in_transaction)
        finally:
            con.close()

    def test_readers_never_see_a_missing_view(self) -> None:
        errors: list[str] = []
        reads = [0]
        stop = threading.Event()
        start = threading.Barrier(2)

        def reader() -> None:
            con = self.connect(readonly=True)
            try:
                start.wait(timeout=10)
                while not stop.is_set():
                    for name in VIEWS:
                        try:
                            con.execute(f"SELECT * FROM {name}").fetchall()
                            reads[0] += 1
                        except sqlite3.OperationalError as exc:
                            errors.append(str(exc))
            finally:
                con.close()

        thread = threading.Thread(target=reader)
        thread.start()
        con = self.connect()
        try:
            start.wait(timeout=10)
            for i in range(ROUNDS):
                if i < STALE_ROUNDS:
                    # Put an out-of-date view back in one transaction so migrate has work to do.
                    con.execute("BEGIN IMMEDIATE")
                    con.execute("DROP VIEW v_open_clocks")
                    con.execute("CREATE VIEW v_open_clocks AS SELECT 1 AS id, '' AS person")
                    con.commit()
                ryd.migrate(con)
        finally:
            stop.set()
            thread.join(timeout=30)
            con.close()
        self.assertEqual(errors, [])
        self.assertGreater(reads[0], 0)


if __name__ == "__main__":
    unittest.main()
