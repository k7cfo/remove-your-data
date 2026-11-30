# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import contextlib
import io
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
        self.assertEqual(self.cli("add-primary", "--name", "A")[0], 0)
        rc, _, err = self.cli("add-primary", "--name", "B")
        self.assertEqual(rc, 1)
        self.assertIn("already exists", err)

    def test_name_is_required(self) -> None:
        rc, _, err = self.cli("add-primary", "--name", "   ")
        self.assertEqual(rc, 1)
        self.assertIn("Name required", err)

    def test_intake_complete_is_for_the_primary_only(self) -> None:
        self.cli("add-primary", "--name", "A")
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
        self.cli("add-primary", "--name", "A")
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


if __name__ == "__main__":
    unittest.main()
