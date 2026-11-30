# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Consent gates fail closed: only the known consented values pass. Synthetic data only."""
from __future__ import annotations

import contextlib
import io
import os
import unittest
from unittest import mock

import test_ryd as support

ryd = support.ryd
ryd_reply = ryd._reply_module()
STRAYS = ("Unconfirmed", "unconfirmed ", "", "SELF", "self ", "consented", "none")


class ConsentGateTests(support.WorkspaceCase):
    def setUp(self) -> None:
        super().setUp()
        with self.connect() as con:
            self.pid = support.add_primary(con, name="Sam Example")
            ryd.add_identifier(con, self.pid, "email", "sam.example@example.invalid")
            con.commit()

    def set_basis(self, value: str) -> None:
        with self.connect() as con:
            con.execute("UPDATE person SET consent_basis = ? WHERE id = ?", (value, self.pid))
            con.commit()

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ryd.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_helper_is_an_exact_allow_list(self) -> None:
        for ok in ("self", "parent_of_minor", "authorized_agent"):
            self.assertTrue(ryd.consent_ok(ok))
        for bad in (*STRAYS, "unconfirmed", None):
            self.assertFalse(ryd.consent_ok(bad), repr(bad))

    def test_reply_list_matches_ryd(self) -> None:
        self.assertEqual(
            tuple(ryd_reply.CONSENT_OK),
            tuple(c for c in ryd.CONSENT if c != "unconfirmed"),
        )
        self.assertEqual(tuple(ryd.CONSENT_OK), tuple(ryd_reply.CONSENT_OK))

    def test_pack_runs_for_consented_and_skips_strays(self) -> None:
        rc, out, err = self.run_cli("pack", "--workspace", str(self.workspace))
        self.assertEqual(rc, 0)
        self.assertNotIn("# skip", err)
        self.assertTrue(out.strip())
        for value in STRAYS:
            with self.subTest(value=value):
                self.set_basis(value)
                rc, out, err = self.run_cli("pack", "--workspace", str(self.workspace))
                self.assertIn("# skip Sam Example (unconfirmed consent)", err)
                self.assertNotIn("sam.example", out)

    def test_serp_check_skips_strays(self) -> None:
        env = {"SERPAPI_API_KEY": "synthetic-key"}
        for value, expect_call in (("self", True), *((v, False) for v in STRAYS)):
            with self.subTest(value=value):
                self.set_basis(value)
                with mock.patch.dict(os.environ, env), \
                        mock.patch.object(ryd, "serpapi_account_left", return_value=None), \
                        mock.patch.object(ryd, "serpapi_check", return_value=[]) as check:
                    self.run_cli("serp-check", "--workspace", str(self.workspace), "--serpapi")
                self.assertEqual(check.called, expect_call)

    def test_law_person_filing_refuses_strays(self) -> None:
        with self.connect() as con:
            self.assertEqual(ryd.law_person(con, self.pid, filing=True)["id"], self.pid)
        for value in STRAYS:
            with self.subTest(value=value):
                self.set_basis(value)
                with self.connect() as con, self.assertRaises(ValueError):
                    ryd.law_person(con, self.pid, filing=True)

    def test_attest_residency_refuses_strays(self) -> None:
        for value in STRAYS:
            with self.subTest(value=value):
                self.set_basis(value)
                with self.connect() as con, self.assertRaises(ValueError):
                    ryd.record_attestation(con, self.pid, "CO")

    def test_default_filing_mode_refuses_strays(self) -> None:
        with self.connect() as con:
            person = dict(con.execute("SELECT * FROM person WHERE id = ?", (self.pid,)).fetchone())
        self.assertEqual(ryd.default_filing_mode(person), "self")
        for value in STRAYS:
            with self.subTest(value=value):
                self.assertIsNone(ryd.default_filing_mode({**person, "consent_basis": value}))

    def test_reply_gates_refuse_strays(self) -> None:
        with self.connect() as con:
            self.assertEqual(ryd_reply._person(con, self.pid)["id"], self.pid)
        for value in STRAYS:
            with self.subTest(value=value):
                self.set_basis(value)
                with self.connect() as con, self.assertRaises(ValueError):
                    ryd_reply._person(con, self.pid)

    def test_migrate_normalises_stray_values_idempotently(self) -> None:
        with self.connect() as con:
            con.execute(
                "UPDATE person SET consent_basis = 'Unconfirmed', relationship = 'Spouse' WHERE id = ?",
                (self.pid,),
            )
            good = support.add_primary(con, name="Kept Example")
            con.commit()
        with self.connect() as con:
            ryd.migrate(con)
            ryd.migrate(con)
            row = con.execute(
                "SELECT consent_basis, relationship FROM person WHERE id = ?", (self.pid,)
            ).fetchone()
            kept = con.execute(
                "SELECT consent_basis, relationship FROM person WHERE id = ?", (good,)
            ).fetchone()
        self.assertEqual((row[0], row[1]), ("unconfirmed", "spouse"))
        self.assertEqual((kept[0], kept[1]), ("self", "self"))

    def test_migrate_keeps_case_variants_and_rewrites_only_garbage(self) -> None:
        cases = [
            (" SELF ", " SELF ", "self", "self"),
            ("Unconfirmed", "SPOUSE", "unconfirmed", "spouse"),
            ("garbage", "garbage", "unconfirmed", "other"),
        ]
        with self.connect() as con:
            ids = []
            for i, (basis, rel, _b, _r) in enumerate(cases):
                pid = support.add_primary(con, name=f"Case Example {i}")
                con.execute(
                    "UPDATE person SET consent_basis = ?, relationship = ? WHERE id = ?",
                    (basis, rel, pid),
                )
                ids.append(pid)
            con.commit()
        with self.connect() as con:
            ryd.migrate(con)
            for pid, (_a, _b, want_basis, want_rel) in zip(ids, cases):
                row = con.execute(
                    "SELECT consent_basis, relationship FROM person WHERE id = ?", (pid,)
                ).fetchone()
                self.assertEqual((row[0], row[1]), (want_basis, want_rel))


if __name__ == "__main__":
    unittest.main()
