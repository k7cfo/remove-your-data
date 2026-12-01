# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import contextlib
import io
import os
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path

import test_ryd as support

ryd = support.ryd

OLD_CLOCK = """
CREATE TABLE person (id INTEGER PRIMARY KEY, legal_name TEXT NOT NULL,
  residency_country TEXT NOT NULL, residency_region TEXT,
  timezone TEXT NOT NULL DEFAULT 'UTC', cadence_hours INTEGER NOT NULL DEFAULT 168,
  anonymity_mode TEXT NOT NULL DEFAULT 'dedicated', household_scope INTEGER NOT NULL DEFAULT 0,
  intake_complete INTEGER NOT NULL DEFAULT 0, created_at_utc TEXT NOT NULL, notes TEXT);
CREATE TABLE clock (id INTEGER PRIMARY KEY, person_id INTEGER NOT NULL, listing_id INTEGER,
  broker_id INTEGER, kind TEXT NOT NULL CHECK (kind IN
  ('verify_email','site_window','legal_response','drop_45d','drop_90d','rescan')),
  legal_basis TEXT, started_at_utc TEXT NOT NULL, due_at_utc TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', notes TEXT);
INSERT INTO person (legal_name, residency_country, created_at_utc)
  VALUES ('Synthetic person', 'US', '2026-01-01T00:00:00Z');
INSERT INTO clock (person_id, kind, started_at_utc, due_at_utc)
  VALUES (1, 'rescan', '2026-01-01T00:00:00Z', '2026-02-01T00:00:00Z');
"""


def link_clock(con: sqlite3.Connection) -> None:
    """Insert a privacy_request row and link clock 1 to it."""
    con.execute("INSERT INTO broker (name) VALUES ('Synthetic broker')")
    con.execute(
        """
        INSERT INTO privacy_request (person_id, broker_id, region, pack_id, pack_version,
          universal, selection_reason, rights, sender, template_id, rendered_text,
          rendered_sha256, assumptions, created_at_utc)
        VALUES (1, 1, 'GA', 'p', '1', 0, 'r', '[]', 's', 't', 'x', 'h', 'a', '2026')
        """
    )
    con.execute("INSERT INTO privacy_request_clock VALUES (1, 1, 'main')")


class MigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-test-")
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "old.db"

    def old_db(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        con.executescript(OLD_CLOCK)
        return con

    def test_clock_rebuild_keeps_child_foreign_keys(self) -> None:
        con = self.old_db()
        try:
            ryd.migrate(con)
            sql = con.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'privacy_request_clock'"
            ).fetchone()[0]
            self.assertNotIn("clock_rebuild", sql)
            con.execute("PRAGMA foreign_keys = ON")
            link_clock(con)  # raised "no such table: main.clock_rebuild" before the fix
            self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(con.execute("SELECT kind FROM clock").fetchone()[0], "rescan")
        finally:
            con.close()

    def test_migrate_repairs_a_workspace_the_old_rebuild_broke(self) -> None:
        con = self.old_db()
        try:
            ryd.migrate(con)
            con.commit()
            con.execute("PRAGMA foreign_keys = OFF")
            con.execute("PRAGMA writable_schema = ON")
            con.execute(
                "UPDATE sqlite_master SET sql = REPLACE(sql, 'REFERENCES clock(id)', "
                "'REFERENCES \"clock_rebuild\"(id)') WHERE name = 'privacy_request_clock'"
            )
            con.execute("PRAGMA writable_schema = OFF")
            con.commit()
        finally:
            con.close()
        con = sqlite3.connect(self.db)
        con.row_factory = sqlite3.Row
        try:
            ryd.migrate(con)
            con.execute("PRAGMA foreign_keys = ON")
            link_clock(con)
        finally:
            con.close()


class LifecycleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_connect_refuses_a_missing_database_and_creates_nothing(self) -> None:
        ws = self.root / "nothing-here"
        ws.mkdir()
        for readonly in (True, False):
            with self.subTest(readonly=readonly):
                with self.assertRaises(FileNotFoundError):
                    ryd.connect(ws / "takedown.db", readonly=readonly)
        self.assertEqual(list(ws.iterdir()), [])

    def test_missing_workspace_is_a_message_not_a_traceback(self) -> None:
        ws = self.root / "nothing-here"
        ws.mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = ryd.main(["settings", "--workspace", str(ws)])
        self.assertEqual(rc, 1)
        self.assertIn("ryd.py init", err.getvalue())
        self.assertEqual(list(ws.iterdir()), [])

    def test_with_block_closes_the_connection(self) -> None:
        db = ryd.init_workspace(self.root / "ws")
        with ryd.connect(db, readonly=True) as con:
            con.execute("SELECT 1")
        with self.assertRaises(sqlite3.ProgrammingError):
            con.execute("SELECT 1")

    def test_init_does_not_chmod_an_existing_directory_with_other_files(self) -> None:
        shared = self.root / "shared"
        shared.mkdir()
        (shared / "keep.txt").write_text("not ours")
        os.chmod(shared, 0o755)
        ryd.init_workspace(shared)
        self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o755)

    def test_init_locks_down_a_directory_it_creates(self) -> None:
        ws = self.root / "fresh"
        ryd.init_workspace(ws)
        self.assertEqual(stat.S_IMODE(ws.stat().st_mode), 0o700)

    def test_init_locks_down_an_existing_empty_directory(self) -> None:
        ws = self.root / "empty"
        ws.mkdir()
        os.chmod(ws, 0o755)
        ryd.init_workspace(ws)
        for path in (ws, ws / "evidence", ws / "exports"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700, path)

    def test_init_relocks_a_workspace_that_holds_only_its_own_entries(self) -> None:
        ws = self.root / "again"
        ryd.init_workspace(ws)
        os.chmod(ws, 0o755)
        ryd.init_workspace(ws)
        self.assertEqual(stat.S_IMODE(ws.stat().st_mode), 0o700)


    def test_init_relocks_a_workspace_holding_paper_log_and_budget_files(self) -> None:
        ws = self.root / "paper"
        ws.mkdir()
        for name in ("serpapi-usage.json", "roster.md", "action-log.csv", "leftovers.md", "clocks.md",
                     "serp-hosts.txt"):
            (ws / name).write_text("synthetic\n")
        os.chmod(ws, 0o755)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            ryd.init_workspace(ws)
        self.assertEqual(stat.S_IMODE(ws.stat().st_mode), 0o700)
        self.assertEqual(err.getvalue(), "")

    def test_init_warns_once_when_it_leaves_a_shared_folder_alone(self) -> None:
        shared = self.root / "shared-warn"
        shared.mkdir()
        (shared / "keep.txt").write_text("not ours")
        os.chmod(shared, 0o755)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            ryd.init_workspace(shared)
        self.assertEqual(stat.S_IMODE(shared.stat().st_mode), 0o755)
        self.assertEqual(
            err.getvalue().splitlines(),
            [f"workspace {shared} has other files, so its permissions were not changed; consider chmod 700"],
        )

    def test_init_does_not_warn_about_an_already_private_folder(self) -> None:
        private = self.root / "private-other"
        private.mkdir()
        (private / "keep.txt").write_text("not ours")
        os.chmod(private, 0o700)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            ryd.init_workspace(private)
        self.assertEqual(err.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
