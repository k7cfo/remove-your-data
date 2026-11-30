# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Check-then-insert writers take the write lock first. Synthetic data only.

Each round releases THREADS writers from a Barrier, every one on its own sqlite
connection to the same on-disk database, and asserts the resulting row counts.
"""
from __future__ import annotations

import sqlite3
import threading
import unittest
from pathlib import Path
from typing import Any, Callable

import test_ryd as support

ryd = support.ryd
reply = ryd._reply_module()
THREADS = 6
ROUNDS = 8


class RaceCase(support.WorkspaceCase):
    def fresh(self, name: str) -> Path:
        return ryd.init_workspace(Path(self.tmp.name) / name)

    def race(self, db: Path, work: Callable[[sqlite3.Connection, int], Any]) -> tuple[list[Any], list[BaseException]]:
        """Run work(con, i) on THREADS threads at once; commit on success, roll back on error."""
        barrier = threading.Barrier(THREADS)
        results: list[Any] = [None] * THREADS
        errors: list[BaseException] = []

        def run(i: int) -> None:
            con = ryd.connect(db, readonly=False)
            try:
                barrier.wait(timeout=10)
                results[i] = work(con, i)
                con.commit()
            except ValueError as exc:
                con.rollback()
                results[i] = exc
            except BaseException as exc:  # noqa: BLE001 - the test asserts there are none
                con.rollback()
                errors.append(exc)
            finally:
                con.close()

        threads = [threading.Thread(target=run, args=(i,)) for i in range(THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=60)
        return results, errors

    def count(self, db: Path, sql: str, args: tuple = ()) -> int:
        con = ryd.connect(db, readonly=True)
        try:
            return int(con.execute(sql, args).fetchone()[0])
        finally:
            con.close()

    def seed_case(self, db: Path) -> tuple[int, int]:
        con = ryd.connect(db, readonly=False)
        try:
            pid = support.add_primary(con)
            bid = ryd.broker_id_for(con, "Example Broker")
            con.commit()
        finally:
            con.close()
        return pid, bid


class RosterCapTests(RaceCase):
    def test_household_cap_holds(self) -> None:
        for r in range(ROUNDS):
            db = self.fresh(f"fam{r}")
            con = ryd.connect(db, readonly=False)
            support.add_primary(con)
            for i in range(ryd.MAX_PEOPLE - 3):  # leaves room for exactly two more
                ryd.add_family_member(con, {"legal_name": f"Kid {i}"})
            con.commit()
            con.close()
            results, errors = self.race(
                db, lambda c, i: ryd.add_family_member(c, {"legal_name": f"New {i}"})
            )
            self.assertEqual(errors, [], f"round {r}")
            self.assertEqual(self.count(db, "SELECT COUNT(*) FROM person"), ryd.MAX_PEOPLE, f"round {r}")
            self.assertEqual(sum(isinstance(x, int) for x in results), 2, f"round {r}")
            self.assertEqual(sum(isinstance(x, ValueError) for x in results), THREADS - 2)

    def test_identifier_cap_holds(self) -> None:
        for r in range(ROUNDS):
            db = self.fresh(f"ident{r}")
            con = ryd.connect(db, readonly=False)
            pid = support.add_primary(con)
            for i in range(ryd.MAX_IDENTS - 1 - 2):  # the name identifier is one; two slots left
                ryd.add_identifier(con, pid, "alias", f"alias {i}")
            con.commit()
            con.close()
            results, errors = self.race(
                db, lambda c, i: ryd.add_identifier(c, pid, "alias", f"racer {i}")
            )
            self.assertEqual(errors, [], f"round {r}")
            self.assertEqual(
                self.count(db, "SELECT COUNT(*) FROM identifier WHERE person_id = ?", (pid,)),
                ryd.MAX_IDENTS,
                f"round {r}",
            )
            self.assertEqual(sum(isinstance(x, ValueError) for x in results), THREADS - 2)

    def test_verify_email_lands_on_one_person(self) -> None:
        for r in range(ROUNDS):
            db = self.fresh(f"mail{r}")
            con = ryd.connect(db, readonly=False)
            support.add_primary(con)
            kid = ryd.add_family_member(con, {"legal_name": "Kid", "relationship": "child"})
            con.commit()
            con.close()
            results, errors = self.race(
                db, lambda c, i: ryd.add_identifier(c, 1 + (i % 2) * (kid - 1), "email", "shared@example.com")
            )
            self.assertEqual(errors, [], f"round {r}")
            owners = self.count(
                db, "SELECT COUNT(DISTINCT person_id) FROM identifier WHERE kind = 'email' AND normalized = 'shared@example.com'"
            )
            self.assertEqual(owners, 1, f"round {r}")


class ReplyRaceTests(RaceCase):
    def test_broker_id_for_has_no_integrity_error(self) -> None:
        for r in range(ROUNDS):
            db = self.fresh(f"broker{r}")
            results, errors = self.race(db, lambda c, i: ryd.broker_id_for(c, "Racing Broker"))
            self.assertEqual(errors, [], f"round {r}")
            self.assertEqual(len(set(results)), 1, f"round {r}")
            self.assertEqual(self.count(db, "SELECT COUNT(*) FROM broker WHERE name = 'Racing Broker'"), 1)

    def test_open_filed_makes_one_case(self) -> None:
        for r in range(ROUNDS):
            db = self.fresh(f"filed{r}")
            pid, bid = self.seed_case(db)
            results, errors = self.race(
                db,
                lambda c, i: reply.open_filed(c, person_id=pid, broker_id=bid, received_on="2026-01-05"),
            )
            self.assertEqual(errors, [], f"round {r}")
            self.assertEqual(
                self.count(db, "SELECT COUNT(*) FROM broker_case WHERE person_id = ? AND broker_id = ?", (pid, bid)),
                1,
                f"round {r}",
            )

    def test_mark_sent_succeeds_once(self) -> None:
        for r in range(ROUNDS):
            db = self.fresh(f"sent{r}")
            pid, bid = self.seed_case(db)
            con = ryd.connect(db, readonly=False)
            case_id = reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-01-05")["case_id"]
            con.execute(
                "UPDATE broker_case SET draft_kind = 'follow_up', draft_status = 'awaiting_approval', "
                "draft_text = 'draft', draft_sha256 = ? WHERE id = ?",  # as production stores it
                (reply.sha256_text("draft"), case_id),
            )
            con.commit()
            clocks = int(con.execute("SELECT COUNT(*) FROM clock").fetchone()[0])
            con.close()
            results, errors = self.race(db, lambda c, i: reply.mark_sent(c, case_id=case_id))
            self.assertEqual(errors, [], f"round {r}")
            self.assertEqual(sum(isinstance(x, dict) for x in results), 1, f"round {r}")
            for x in results:
                if isinstance(x, ValueError):
                    self.assertIn("no draft is awaiting approval", str(x))
            self.assertEqual(
                self.count(db, "SELECT COUNT(*) FROM action_log WHERE action = 'mark_sent'"), 1, f"round {r}"
            )
            self.assertLessEqual(self.count(db, "SELECT COUNT(*) FROM clock"), clocks + 1, f"round {r}")
            self.assertEqual(
                self.count(db, "SELECT silence_rung FROM broker_case WHERE id = ?", (case_id,)), 1, f"round {r}"
            )


class BeginWriteTests(RaceCase):
    def test_begin_write_is_a_noop_inside_a_transaction(self) -> None:
        db = self.fresh("noop")
        con = ryd.connect(db, readonly=False)
        try:
            ryd.begin_write(con)
            self.assertTrue(con.in_transaction)
            ryd.begin_write(con)  # would raise "cannot start a transaction within a transaction"
            self.assertTrue(con.in_transaction)
            con.rollback()
            self.assertFalse(con.in_transaction)
        finally:
            con.close()


if __name__ == "__main__":
    unittest.main()
