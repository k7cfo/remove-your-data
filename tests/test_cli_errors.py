# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import contextlib
import io
import os
import stat
import unittest
from pathlib import Path

import test_ryd as support

ryd = support.ryd


class CliCase(support.WorkspaceCase):
    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ryd.main([argv[0], "--workspace", str(self.workspace), *argv[1:]])
        return rc, out.getvalue(), err.getvalue()


class SettingsTests(CliCase):
    def test_apply_people_alone_is_a_change_and_applies(self) -> None:
        with self.connect() as con:
            support.add_primary(con)
            con.execute("UPDATE person SET cadence_hours = 1, anonymity_mode = 'max'")
            con.commit()
        rc, _, _ = self.run_cli("settings", "--apply-people")
        self.assertEqual(rc, 0)
        with self.connect(readonly=True) as con:
            row = con.execute("SELECT cadence_hours, anonymity_mode FROM person").fetchone()
        self.assertEqual((row[0], row[1]), (168, "dedicated"))

    def test_show_with_a_change_flag_is_refused_not_ignored(self) -> None:
        rc, _, err = self.run_cli("settings", "--show", "--cadence", "1d")
        self.assertEqual(rc, 2)
        self.assertIn("--show", err)
        with self.connect(readonly=True) as con:
            self.assertEqual(ryd.get_settings(con)["cadence_hours"], "168")

    def test_plain_settings_still_prints(self) -> None:
        rc, out, _ = self.run_cli("settings")
        self.assertEqual(rc, 0)
        self.assertIn("cadence_hours=168", out)


class UnknownPersonTests(CliCase):
    def test_recap_report_and_next_name_a_missing_person(self) -> None:
        with self.connect() as con:
            support.add_primary(con)
            con.commit()
        for cmd in (("recap",), ("report", "--text"), ("next",)):
            with self.subTest(cmd=cmd[0]):
                rc, out, err = self.run_cli(*cmd, "--person-id", "99")
                self.assertEqual(rc, 1)
                self.assertIn("no person 99", err)
                self.assertEqual(out, "")

    def test_known_person_still_reports(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            con.commit()
        rc, out, _ = self.run_cli("report", "--text", "--person-id", str(pid))
        self.assertEqual(rc, 0)
        self.assertTrue(out.strip())


class ReportImageTests(CliCase):
    def test_unwritable_image_path_is_a_message(self) -> None:
        with self.connect() as con:
            support.add_primary(con)
            con.commit()
        blocker = Path(self.workspace) / "blocker"
        blocker.write_text("a file where a directory is needed")
        rc, _, err = self.run_cli("report", "--image", "--backend", "stdlib", "--out", str(blocker / "x.png"))
        self.assertEqual(rc, 1)
        self.assertIn("cannot write", err)

    def test_existing_image_is_tightened_to_0600(self) -> None:
        with self.connect() as con:
            support.add_primary(con)
            con.commit()
        out = Path(self.workspace) / "card.png"
        out.write_bytes(b"old")
        os.chmod(out, 0o644)
        rc, _, _ = self.run_cli("report", "--image", "--backend", "stdlib", "--out", str(out))
        self.assertEqual(rc, 0)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
