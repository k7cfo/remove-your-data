# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Deceased-relative ledger guard tests across CLI, laws, reply engine, recap, and dashboard. Synthetic data only."""
from __future__ import annotations

import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path

import test_ryd as support

ryd = support.ryd
ryd_reply = ryd._reply_module()
ryd_report = ryd._report_module()


class DeceasedRelativeGuardTests(support.WorkspaceCase):
    def _seed_primary(self) -> int:
        with self.connect() as con:
            pid = support.add_primary(con, name="Alex Living")
            ryd.add_identifier(con, pid, "email", "alex.living@example.invalid")
            con.commit()
            return pid

    def test_migrate_adds_deceased_column_to_legacy_person_table(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-dec-mig-") as tmp:
            db = Path(tmp) / "legacy.db"
            con = sqlite3.connect(db)
            con.row_factory = sqlite3.Row
            con.executescript(
                """
                CREATE TABLE person (
                  id INTEGER PRIMARY KEY,
                  legal_name TEXT NOT NULL,
                  residency_country TEXT NOT NULL,
                  residency_region TEXT,
                  timezone TEXT NOT NULL DEFAULT 'UTC',
                  cadence_hours INTEGER NOT NULL DEFAULT 168,
                  anonymity_mode TEXT NOT NULL DEFAULT 'dedicated',
                  household_scope INTEGER NOT NULL DEFAULT 0,
                  relationship TEXT NOT NULL DEFAULT 'self',
                  consent_basis TEXT NOT NULL DEFAULT 'self',
                  active INTEGER NOT NULL DEFAULT 1,
                  drop_filed INTEGER NOT NULL DEFAULT 0,
                  intake_complete INTEGER NOT NULL DEFAULT 1,
                  created_at_utc TEXT NOT NULL
                );
                INSERT INTO person (legal_name, residency_country, residency_region, created_at_utc)
                VALUES ('Legacy Primary', 'US', 'GA', '2026-01-01T00:00:00Z');
                """
            )
            con.commit()
            ryd.migrate(con)
            con.commit()
            cols = ryd.table_cols(con, "person")
            self.assertIn("deceased", cols)
            row = con.execute("SELECT deceased FROM person WHERE id = 1").fetchone()
            self.assertEqual(int(row["deceased"]), 0)
            con.close()

    def test_cli_add_person_and_update_person_deceased_rules(self) -> None:
        primary_id = self._seed_primary()

        # Refuses --deceased with living-person consent.
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ryd.main([
                "add-person", "--workspace", str(self.workspace),
                "--name", "Pat Memorial", "--relationship", "parent",
                "--consent", "authorized_agent", "--deceased",
            ])
        self.assertEqual(rc, 1)
        self.assertIn("memorial", err.getvalue().lower())

        # Succeeds with default unconfirmed consent + --deceased.
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ryd.main([
                "add-person", "--workspace", str(self.workspace),
                "--name", "Pat Memorial", "--relationship", "parent",
                "--region", "CA", "--deceased",
            ])
        self.assertEqual(rc, 0, err.getvalue())
        dec_id = int(out.getvalue().strip())

        with self.connect() as con:
            row = dict(con.execute("SELECT * FROM person WHERE id = ?", (dec_id,)).fetchone())
            self.assertEqual(int(row["deceased"]), 1)
            self.assertEqual(row["consent_basis"], "unconfirmed")
            self.assertEqual(int(row["intake_complete"]), 0)
            self.assertFalse(ryd.search_eligible(row))

        # Cannot mark primary subject deceased.
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ryd.main([
                "update-person", "--workspace", str(self.workspace),
                "--person-id", str(primary_id), "--deceased", "1",
            ])
        self.assertEqual(rc, 1)
        self.assertIn("primary", err.getvalue().lower())

        # Cannot set living consent or drop-filed while deceased.
        for extra in (["--consent", "authorized_agent"], ["--drop-filed", "1"]):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = ryd.main([
                    "update-person", "--workspace", str(self.workspace),
                    "--person-id", str(dec_id), *extra,
                ])
            self.assertEqual(rc, 1)
            self.assertIn("memorial", err.getvalue().lower())

        # Clearing --deceased 0 allows restoring consent cleanly.
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ryd.main([
                "update-person", "--workspace", str(self.workspace),
                "--person-id", str(dec_id), "--deceased", "0", "--consent", "authorized_agent",
            ])
        self.assertEqual(rc, 0, err.getvalue())
        with self.connect() as con:
            row = dict(con.execute("SELECT * FROM person WHERE id = ?", (dec_id,)).fetchone())
            self.assertEqual(int(row["deceased"]), 0)
            self.assertEqual(row["consent_basis"], "authorized_agent")

    def test_marking_existing_member_deceased_revokes_authority_attestation_and_blocks_all_paths(self) -> None:
        self._seed_primary()
        with self.connect() as con:
            fam_id = ryd.add_family_member(
                con,
                {
                    "legal_name": "Morgan Relative",
                    "relationship": "parent",
                    "consent_basis": "authorized_agent",
                    "residency_country": "US",
                    "residency_region": "CA",
                },
            )
            ryd.add_identifier(con, fam_id, "email", "morgan.relative@example.invalid")
            ryd.record_attestation(con, fam_id, "CA", attested_on="2026-08-01")
            ryd.record_filer(con, fam_id, mode="authorized_agent", filer="Alex Living")
            lid = ryd.add_listing(
                con, fam_id, "Spokeo", "https://www.spokeo.com/Morgan-Relative/California/p1", status="filed",
            )
            bid = int(con.execute("SELECT id FROM broker WHERE name = 'Spokeo'").fetchone()["id"])
            ryd_reply.open_filed(
                con, person_id=fam_id, broker_id=bid, listing_id=lid,
                received_on="2026-08-01", today=date(2026, 8, 1),
            )
            con.commit()

            # Mark deceased: revokes attestation & filing authority, resets consent/intake/drop.
            ryd.update_person(con, fam_id, deceased=1)
            con.commit()

            row = dict(con.execute("SELECT * FROM person WHERE id = ?", (fam_id,)).fetchone())
            self.assertEqual(int(row["deceased"]), 1)
            self.assertEqual(row["consent_basis"], "unconfirmed")
            self.assertEqual(int(row["intake_complete"]), 0)
            self.assertIsNone(ryd.current_attestation(con, fam_id))
            self.assertIsNone(ryd.current_filer(con, fam_id))
            # Even if consent & intake were forced in raw SQL, search_eligible stays False.
            self.assertFalse(ryd.search_eligible({**row, "consent_basis": "authorized_agent", "intake_complete": 1}))

            # Living-person gates refuse with memorial/executor guidance.
            for label, fn in (
                ("record_attestation", lambda: ryd.record_attestation(con, fam_id, "CA", attested_on="2026-08-05")),
                ("record_filer", lambda: ryd.record_filer(con, fam_id, mode="authorized_agent")),
                ("plan_law_request", lambda: ryd.plan_law_request(con, fam_id, rights=["delete"], today=date(2026, 8, 5))),
                ("create_law_request", lambda: ryd.create_law_request(con, fam_id, "Spokeo", rights=["delete"], today=date(2026, 8, 5))),
                ("add_listing", lambda: ryd.add_listing(con, fam_id, "Whitepages", "https://www.whitepages.com/name/Morgan-Relative")),
                ("reply open_filed", lambda: ryd_reply.open_filed(con, person_id=fam_id, broker_id=bid, received_on="2026-08-05", today=date(2026, 8, 5))),
            ):
                with self.subTest(gate=label):
                    with self.assertRaisesRegex(ValueError, "memorial|executor"):
                        fn()

            # Existing cases for a now-deceased person are excluded from build_queue.
            q = ryd_reply.build_queue(con, today=date(2026, 10, 10), person_id=fam_id)
            self.assertEqual(q["items"], [])

        # ryd.py pack skips the deceased relative and warns on stderr.
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ryd.main(["pack", "--workspace", str(self.workspace)])
        self.assertEqual(rc, 0)
        self.assertIn("Alex Living", out.getvalue())
        self.assertNotIn("Morgan Relative", out.getvalue())
        self.assertIn("Morgan Relative", err.getvalue())
        self.assertIn("memorial/executor", err.getvalue())

    def test_recap_dashboard_and_roster_suppress_drop_and_show_memorial_guidance(self) -> None:
        primary_id = self._seed_primary()
        with self.connect() as con:
            dec_id = ryd.add_family_member(
                con,
                {
                    "legal_name": "Evelyn Late",
                    "relationship": "parent",
                    "consent_basis": "unconfirmed",
                    "residency_country": "US",
                    "residency_region": "CA",
                    "deceased": "1",
                },
            )
            con.commit()

            # Recap focused on primary shows deceased relative cleanly without CA DROP pending.
            primary_rep = ryd.load_report(con, primary_id)
            primary_recap = ryd_report.render_recap(primary_rep, ryd_report.card_model(primary_rep))
            self.assertIn("deceased (memorial/executor path)", primary_recap)
            self.assertNotIn("CA DROP pending", primary_recap)

            # Recap focused on deceased relative shows memorial NEXT guidance.
            dec_rep = ryd.load_report(con, dec_id)
            dec_recap = ryd_report.render_recap(dec_rep, ryd_report.card_model(dec_rep))
            self.assertIn("NEXT: deceased relative", dec_recap)
            self.assertIn("memorial/executor", dec_recap)

            # Dashboard / suppresses DROP not filed and displays deceased tag + banner.
            dash_html = ryd.render_html(dec_rep, live=True)
            self.assertIn("deceased · memorial/executor path", dash_html)
            self.assertIn("Deceased relative (memorial / executor path).", dash_html)
            self.assertNotIn("DROP not filed", dash_html)

            # Roster shows deceased callout, hides living consent form, and offers Clear deceased flag.
            roster_html = ryd.render_roster(dec_rep)
            self.assertIn("Deceased relative (memorial / executor path).", roster_html)
            self.assertIn("Clear deceased flag", roster_html)
            self.assertIn('name="deceased" value="1"', roster_html)
            self.assertNotIn('value="set_consent"', roster_html)

            # Roster POST set_consent refuses living consent on deceased relative.
            with self.assertRaisesRegex(ValueError, "deceased"):
                ryd.apply_roster_post(
                    con,
                    {"action": "set_consent", "person_id": str(dec_id), "consent_basis": "authorized_agent"},
                )

            # Roster POST set_deceased clears flag cleanly.
            dest = ryd.apply_roster_post(
                con,
                {"action": "set_deceased", "person_id": str(dec_id), "deceased": "0"},
            )
            con.commit()
            self.assertEqual(dest, f"/roster?p={dec_id}")
            row = con.execute("SELECT deceased FROM person WHERE id = ?", (dec_id,)).fetchone()
            self.assertEqual(int(row["deceased"]), 0)


if __name__ == "__main__":
    unittest.main()
