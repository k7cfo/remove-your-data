# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import contextlib
import io
import unittest

import test_ryd as support


ryd = support.ryd
HUGE = "99999999999999999999"


class CliBoundsTests(support.WorkspaceCase):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = ryd.main(list(argv))
            except SystemExit as exc:
                code = int(exc.code or 0)
        return code, out.getvalue(), err.getvalue()

    def person(self) -> int:
        with self.connect() as con:
            pid = support.add_primary(con)
            con.commit()
        return pid

    def test_huge_ids_are_argparse_errors(self) -> None:
        ws = str(self.workspace)
        cases = [
            ("reply", "--case-id", HUGE, "--text", "hi"),
            ("reply", "--listing-id", HUGE, "--text", "hi"),
            ("reply", "--request-id", HUGE, "--text", "hi"),
            ("recheck", "--case-id", HUGE, "--outcome", "missing"),
            ("mark-sent", "--case-id", HUGE),
            ("next", "--person-id", HUGE),
            ("recap", "--person-id", HUGE),
            ("report", "--person-id", HUGE),
            ("add-ident", "--person-id", HUGE, "--kind", "email", "--value", "a@example.com"),
            ("law-plan", "--person-id", HUGE),
            ("law-request", "--person-id", HUGE, "--controller", "Acme"),
            ("law-event", "--request-id", HUGE, "--event", "sent"),
            ("attest-residency", "--person-id", HUGE, "--region", "CA"),
            ("record-filer", "--person-id", HUGE, "--mode", "self"),
            ("next", "--person-id", "0"),
            ("next", "--person-id", "-3"),
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(argv[0], "--workspace", ws, *argv[1:])
                self.assertEqual(code, 2)
                self.assertIn("out of range", err)
                self.assertNotIn("Traceback", err)

    def test_normal_id_still_parses(self) -> None:
        pid = self.person()
        code, _, err = self.run_cli("next", "--workspace", str(self.workspace), "--person-id", str(pid))
        self.assertNotEqual(code, 2, err)

    def test_extreme_dates_are_clean_errors(self) -> None:
        pid = self.person()
        ws = str(self.workspace)
        for argv in (
            ("law-plan", "--person-id", str(pid), "--on", "9999-12-31"),
            ("law-request", "--person-id", str(pid), "--controller", "Acme", "--on", "9999-12-31"),
            ("reply", "--filed", "--broker", "Acme", "--person-id", str(pid),
             "--received", "9999-12-30", "--on", "9999-12-31"),
            ("reply", "--filed", "--broker", "Acme", "--person-id", str(pid),
             "--received", "1800-01-01"),
        ):
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(argv[0], "--workspace", ws, *argv[1:])
                self.assertEqual(code, 1, err)
                self.assertIn("out of supported range", err)
                self.assertNotIn("Traceback", err)

    def test_empty_on_is_rejected_not_today(self) -> None:
        pid = self.person()
        ws = str(self.workspace)
        for argv in (
            ("next", "--person-id", str(pid), "--on", ""),
            ("mark-sent", "--case-id", "1", "--on", ""),
            ("recheck", "--case-id", "1", "--outcome", "missing", "--on", ""),
            ("reply", "--text", "hi", "--broker", "Acme", "--person-id", str(pid), "--on", ""),
        ):
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(argv[0], "--workspace", ws, *argv[1:])
                self.assertNotEqual(code, 0)
                self.assertIn("expected YYYY-MM-DD", err)

    def test_empty_law_dates_are_rejected_not_today_or_ignored(self) -> None:
        pid = self.person()
        ws = str(self.workspace)
        for argv in (
            ("attest-residency", "--person-id", str(pid), "--region", "GA", "--confirm", "--on", ""),
            ("law-event", "--request-id", "1", "--event", "closed", "--date", ""),
            ("law-request", "--person-id", str(pid), "--controller", "Acme", "--received", ""),
        ):
            with self.subTest(argv=argv):
                code, _, err = self.run_cli(argv[0], "--workspace", ws, *argv[1:])
                self.assertNotEqual(code, 0)
                self.assertIn("expected YYYY-MM-DD", err)


if __name__ == "__main__":
    unittest.main()
