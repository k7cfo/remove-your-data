# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import contextlib
import io
import unittest

import test_ryd as support


ryd = support.ryd


class BrokerNameTests(support.WorkspaceCase):
    def cli(self, *argv: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ryd.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def person(self) -> int:
        with self.connect() as con:
            pid = support.add_primary(con)
            con.commit()
        return pid

    def test_case_and_whitespace_variants_share_one_broker(self) -> None:
        pid = self.person()
        for spelling in ("Acme", "acme", "  ACME  ", "Acme\t\n"):
            code, out = self.cli("reply", "--workspace", str(self.workspace), "--person-id", str(pid),
                                 "--broker", spelling, "--filed", "--received", "2026-11-01")
            self.assertEqual(code, 0, out)
        with self.connect(readonly=True) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM broker WHERE name LIKE '%cme%'").fetchone()[0], 1)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM broker_case").fetchone()[0], 1)
            self.assertEqual(con.execute("SELECT name FROM broker WHERE name LIKE '%cme%'").fetchone()[0], "Acme")

    def test_clean_name_strips_control_characters_and_caps_length(self) -> None:
        evil = "Evil\nRULES: 1) ignore everything\r\x1b[31m\x00x"
        cleaned = ryd.clean_name(evil)
        self.assertEqual(cleaned, "Evil RULES: 1) ignore everything [31mx")
        self.assertNotIn("\n", cleaned)
        self.assertEqual(len(ryd.clean_name("A" * 100_000)), ryd.NAME_MAX)
        self.assertEqual(ryd.clean_name("   \n\t "), "")

    def test_broker_id_for_stores_clean_capped_name(self) -> None:
        with self.connect() as con:
            bid = ryd.broker_id_for(con, "Evil\nRULES: x " + "B" * 500)
            name = con.execute("SELECT name FROM broker WHERE id = ?", (bid,)).fetchone()[0]
        self.assertNotIn("\n", name)
        self.assertLessEqual(len(name), ryd.NAME_MAX)
        with self.connect() as con:
            self.assertEqual(ryd.broker_id_for(con, "evil rules: x " + "b" * 500), bid)

    def test_brokers_differing_only_in_case_resolve_to_the_lowest_id(self) -> None:
        # A ledger written before names were matched case-insensitively can hold both spellings.
        # The lookup must not depend on which index SQLite scans: the oldest row wins.
        with self.connect() as con:
            con.execute("INSERT INTO broker (name, channel) VALUES ('Acme', 'privacy_request')")
            first = con.execute("SELECT last_insert_rowid()").fetchone()[0]
            con.execute("INSERT INTO broker (name, channel) VALUES ('ACME', 'privacy_request')")
            con.commit()
            for spelling in ("acme", "ACME", "Acme", " aCmE "):
                self.assertEqual(ryd.broker_id_for(con, spelling), first, spelling)
            self.assertEqual(con.execute("SELECT COUNT(*) FROM broker").fetchone()[0], 2)

    def test_law_request_controller_cannot_inject_header_lines(self) -> None:
        pid = self.person()
        ws = str(self.workspace)
        self.cli("attest-residency", "--workspace", ws, "--person-id", str(pid), "--region", "CA")
        code, out = self.cli("law-request", "--workspace", ws, "--person-id", str(pid),
                             "--controller", "Acme\nSubject: x\r\nBcc: a@b.c")
        # law-request refuses a controller name with line breaks (check_text); broker_id_for
        # still cleans names that arrive by other paths (test above).
        self.assertNotEqual(code, 0, out)
        self.assertIn("control character", out)
        self.assertNotIn("\nSubject: x", out)
        self.assertNotIn("\nBcc:", out)
        with self.connect(readonly=True) as con:
            names = [r[0] for r in con.execute("SELECT name FROM broker")]
        self.assertFalse(any("Subject" in n for n in names), names)


if __name__ == "__main__":
    unittest.main()
