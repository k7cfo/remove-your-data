# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import contextlib
import io
import sqlite3
import unittest

import test_ryd as support

ryd = support.ryd


class PrimaryIntakeTests(support.WorkspaceCase):
    def cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ryd.main([argv[0], "--workspace", str(self.workspace), *argv[1:]])
        return rc, out.getvalue(), err.getvalue()

    def test_first_session_flow_reaches_a_search_pack(self) -> None:
        rc, out, _ = self.cli("add-primary", "--name", "Janie  Public", "--region", "ga")
        self.assertEqual((rc, out.strip()), (0, "1"))
        rc, _, err = self.cli("pack")
        self.assertEqual(rc, 1)
        self.assertIn("intake is incomplete", err)
        self.assertEqual(self.cli("intake-complete", "--person-id", "1")[0], 0)
        rc, out, _ = self.cli("pack")
        self.assertEqual(rc, 0)
        self.assertIn('"Janie Public"', out)
        with self.connect(readonly=True) as con:
            row = con.execute("SELECT relationship, consent_basis, residency_region FROM person").fetchone()
        self.assertEqual(tuple(row), ("self", "self", "GA"))

    def test_only_one_primary(self) -> None:
        self.assertEqual(self.cli("add-primary", "--name", "A", "--region", "GA")[0], 0)
        rc, _, err = self.cli("add-primary", "--name", "B", "--region", "GA")
        self.assertEqual(rc, 1)
        self.assertIn("already exists", err)

    def test_name_is_required(self) -> None:
        rc, _, err = self.cli("add-primary", "--name", "   ")
        self.assertEqual(rc, 1)
        self.assertIn("Name required", err)

    def test_intake_complete_is_for_the_primary_only(self) -> None:
        self.cli("add-primary", "--name", "A", "--region", "GA")
        self.cli("add-person", "--name", "Kid", "--relationship", "child", "--consent", "parent_of_minor")
        rc, _, err = self.cli("intake-complete", "--person-id", "2")
        self.assertEqual(rc, 1)
        self.assertIn("primary", err)
        rc, _, err = self.cli("intake-complete", "--person-id", "99")
        self.assertEqual(rc, 1)
        self.assertIn("No such person 99", err)

    def test_new_primary_takes_the_workspace_defaults(self) -> None:
        with self.connect() as con:
            ryd.apply_settings(con, {"cadence": "1d", "anonymity_mode": "max", "timezone": "UTC"})
            con.commit()
        self.cli("add-primary", "--name", "A", "--region", "GA")
        with self.connect(readonly=True) as con:
            row = con.execute("SELECT cadence_hours, anonymity_mode FROM person").fetchone()
        self.assertEqual(tuple(row), (24, "max"))

    def test_country_and_region_are_validated(self) -> None:
        for argv in (("--country", "USA"), ("--country", "U1"), ("--region", "Georgia"), ("--region", "ZZ")):
            rc, _, err = self.cli("add-primary", "--name", "A", *argv)
            self.assertEqual(rc, 1, argv)
            self.assertTrue(err.strip(), argv)
        with self.connect(readonly=True) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM person").fetchone()[0], 0)
        self.assertEqual(self.cli("add-primary", "--name", "A", "--country", "ca", "--region", "ON")[0], 0)


class ResidencyBeforeIntakeTests(support.WorkspaceCase):
    """AGENTS.md: do not search before residency is known, so a US primary needs a state."""

    cli = PrimaryIntakeTests.cli

    def test_us_primary_without_a_region_is_refused(self) -> None:
        rc, _, err = self.cli("add-primary", "--name", "A")
        self.assertEqual(rc, 1)
        self.assertIn("--region", err)
        with self.connect(readonly=True) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM person").fetchone()[0], 0)
        self.assertEqual(self.cli("add-primary", "--name", "A", "--country", "CA")[0], 0)

    def test_intake_complete_refuses_a_us_primary_without_a_state(self) -> None:
        with self.connect() as con:  # an older or hand-made row with no state
            con.execute(
                "INSERT INTO person (legal_name, residency_country, residency_region, relationship, consent_basis,"
                " active, intake_complete, created_at_utc) VALUES ('A', 'US', '', 'self', 'self', 1, 0, 'x')"
            )
            con.commit()
        rc, _, err = self.cli("intake-complete", "--person-id", "1")
        self.assertEqual(rc, 1)
        self.assertIn("add the state first", err)
        with self.connect(readonly=True) as con:
            self.assertEqual(con.execute("SELECT intake_complete FROM person").fetchone()[0], 0)
        rc, out, err = self.cli("pack")
        self.assertEqual(rc, 1)
        self.assertIn("intake is incomplete", err)
        self.assertEqual([line for line in out.splitlines() if not line.startswith("#")], [])


class PrimaryWriteLockTests(support.WorkspaceCase):
    def test_existence_check_runs_under_a_write_lock(self) -> None:
        """A second writer that slips in between the check and the insert must not make two primaries."""
        racer_result: list[str] = []

        def racer() -> None:
            other = sqlite3.connect(self.db, timeout=0)
            other.row_factory = sqlite3.Row
            try:
                ryd.add_primary_person(other, "Synthetic Other", "US", "GA")
                other.commit()
                racer_result.append("inserted")
            except (sqlite3.OperationalError, ValueError) as exc:
                other.rollback()
                racer_result.append(f"refused: {exc}")
            finally:
                other.close()

        fired = []

        def trace(sql: str) -> None:
            if "INSERT INTO person" in sql and not fired:
                fired.append(sql)
                racer()

        with self.connect() as con:
            con.set_trace_callback(trace)
            ryd.add_primary_person(con, "Synthetic Primary", "US", "GA")
            con.set_trace_callback(None)
            con.commit()
        self.assertTrue(fired)
        self.assertEqual(len(racer_result), 1)
        self.assertTrue(racer_result[0].startswith("refused"), racer_result)
        with self.connect(readonly=True) as con:
            self.assertEqual(
                con.execute("SELECT COUNT(*) FROM person WHERE relationship = 'self'").fetchone()[0], 1
            )

    def test_primary_respects_the_household_cap(self) -> None:
        with self.connect() as con:
            for i in range(ryd.MAX_PEOPLE):
                ryd.add_family_member(con, {"legal_name": f"Synthetic Member {i}", "relationship": "other"})
            con.commit()
            with self.assertRaisesRegex(ValueError, "Household cap"):
                ryd.add_primary_person(con, "Synthetic Primary", "US", "GA")
            con.rollback()
        with self.connect(readonly=True) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM person").fetchone()[0], ryd.MAX_PEOPLE)


if __name__ == "__main__":
    unittest.main()
