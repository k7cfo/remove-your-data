# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Request events, filer notes and --out handling for the law commands."""

from __future__ import annotations

import argparse
import contextlib
import io
import tempfile
import unittest
from datetime import date
from pathlib import Path

import test_laws as base

ryd, laws, PACKS = base.ryd, base.laws, base.PACKS
TODAY = date(2026, 10, 29)


class LawEventCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-law-events-")
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.workspace)
        self.con = ryd.connect(self.db, readonly=False)
        self.addCleanup(self.con.close)

    def person(self, consent="self", relationship="self", region="CO") -> int:
        self.con.execute(
            "INSERT INTO person (legal_name, residency_country, residency_region, relationship,"
            " consent_basis, active, intake_complete, created_at_utc) VALUES ('Demo Person', 'US', ?, ?, ?, 1, 1, ?)",
            (region, relationship, consent, ryd.utc_iso()),
        )
        return int(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])

    def request(self, pid: int, **kw):
        ryd.record_attestation(self.con, pid, "CO")
        return ryd.create_law_request(
            self.con, pid, "Example Data Co", rights=["delete", "opt_out"], today=TODAY, packs=PACKS, **kw
        )

    def open_clocks(self) -> list[dict]:
        return [dict(r) for r in self.con.execute("SELECT * FROM clock WHERE status = 'open' ORDER BY id")]


class ExtensionTests(LawEventCase):
    def test_a_second_extension_is_refused_and_leaves_one_open_clock(self) -> None:
        out = self.request(self.person(), received_on="2026-11-02")
        ryd.law_request_event(self.con, out["id"], "extended", "2026-12-17", packs=PACKS)
        with self.assertRaisesRegex(ValueError, "already has an extension"):
            ryd.law_request_event(self.con, out["id"], "extended", "2026-12-18", packs=PACKS)
        self.assertEqual(len(self.open_clocks()), 1)

    def test_a_closed_request_cannot_be_extended(self) -> None:
        out = self.request(self.person(), received_on="2026-11-02")
        ryd.law_request_event(self.con, out["id"], "closed", "2026-11-20", packs=PACKS)
        with self.assertRaisesRegex(ValueError, "closed"):
            ryd.law_request_event(self.con, out["id"], "extended", "2026-11-23", packs=PACKS)
        self.assertEqual(self.open_clocks(), [])


class AppealExtensionTests(LawEventCase):
    def appeal(self, received: str) -> int:
        out = self.request(self.person(), received_on="2026-08-01")
        appeal = ryd.create_law_appeal(self.con, out["id"], packs=PACKS)
        ryd.law_request_event(self.con, appeal["id"], "received", received, packs=PACKS)
        return appeal["id"]

    def appeal_clocks(self, rid: int) -> list[tuple[str, str, str]]:
        return [(r["role"], r["status"], r["due_at_utc"][:10]) for r in self.con.execute(
            "SELECT p.role, c.status, c.due_at_utc FROM clock c JOIN privacy_request_clock p "
            "ON p.clock_id = c.id WHERE p.request_id = ? ORDER BY c.id", (rid,))]

    def test_a_late_appeal_extension_notice_is_refused(self) -> None:
        # CO appeal received 2026-10-01: 45 calendar days, due 2026-11-15.
        rid = self.appeal("2026-10-01")
        with self.assertRaisesRegex(ValueError, "after the appeal response period; the original deadline stands"):
            ryd.law_request_event(self.con, rid, "extended", "2026-11-25", packs=PACKS)
        self.assertEqual(self.appeal_clocks(rid), [("appeal", "open", "2026-11-15")])
        extended_on = self.con.execute("SELECT extended_on FROM privacy_request WHERE id = ?", (rid,)).fetchone()[0]
        self.assertIsNone(extended_on)

    def test_an_appeal_extension_noticed_on_the_due_date_counts(self) -> None:
        rid = self.appeal("2026-10-01")
        ryd.law_request_event(self.con, rid, "extended", "2026-11-15", packs=PACKS)
        self.assertEqual(self.appeal_clocks(rid), [("appeal", "done", "2026-11-15"),
                                                   ("appeal_extended", "open", "2027-01-14")])

    def test_a_closed_appeal_cannot_be_extended(self) -> None:
        rid = self.appeal("2026-10-01")
        ryd.law_request_event(self.con, rid, "closed", "2026-10-20", packs=PACKS)
        with self.assertRaisesRegex(ValueError, "closed"):
            ryd.law_request_event(self.con, rid, "extended", "2026-10-21", packs=PACKS)
        self.assertEqual([c for c in self.appeal_clocks(rid) if c[1] == "open"], [])


class RecordFilerTests(LawEventCase):
    def test_guardian_mode_needs_parent_of_minor_consent(self) -> None:
        adult = self.person(consent="authorized_agent", relationship="parent")
        with self.assertRaisesRegex(ValueError, "parent_of_minor"):
            ryd.record_filer(self.con, adult, mode="guardian")
        kid = self.person(consent="parent_of_minor", relationship="child")
        self.assertGreater(ryd.record_filer(self.con, kid, mode="guardian"), 0)

    def test_unconfirmed_consent_cannot_get_a_filer_note(self) -> None:
        pid = self.person(consent="unconfirmed", relationship="child")
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            ryd.record_filer(self.con, pid, mode="guardian")


class OutFileTests(LawEventCase):
    def test_unwritable_out_rolls_the_request_back(self) -> None:
        pid = self.person()
        ryd.record_attestation(self.con, pid, "CO")
        self.con.commit()
        args = argparse.Namespace(
            workspace=self.workspace, person_id=pid, controller="Zed Data", rights="delete",
            on=None, controller_covered=False, universal=False, received=None,
            out=Path(self.tmp.name) / "no-such-dir" / "x" / "letter.txt",
        )
        # A directory in the way makes write_private_text fail with an OSError.
        (Path(self.tmp.name) / "no-such-dir").write_text("a file, not a directory")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            rc = ryd.cmd_law_request(args)
        self.assertEqual(rc, 1)
        count = self.con.execute("SELECT COUNT(*) FROM privacy_request").fetchone()[0]
        self.assertEqual(count, 0)


if __name__ == "__main__":
    unittest.main()
