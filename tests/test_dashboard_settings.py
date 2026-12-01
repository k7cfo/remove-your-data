# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import argparse
import contextlib
import io
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import ryd  # noqa: E402
import test_ryd as support  # noqa: E402


class DashboardSettingsTests(support.WorkspaceCase):
    def setUp(self) -> None:
        super().setUp()
        with self.connect() as con:
            self.pid = support.add_primary(con)
            self.kid = ryd.add_family_member(
                con, {"legal_name": "Synthetic Kid", "relationship": "child", "consent_basis": "parent_of_minor"}
            )
            con.commit()

    def report(self, person_id=None, fallback=True):
        with self.connect() as con:
            return ryd.load_report(con, person_id, fallback=fallback)

    # C1
    def test_settings_page_does_not_default_to_overwriting_people(self) -> None:
        html = ryd.render_settings(self.report())
        box = html[html.index('name="apply_people"'):].split(">")[0]
        self.assertNotIn("checked", box)
        with self.connect() as con:
            ryd.apply_settings(con, {"cadence_hours": "168", "paused": "0", "anonymity_mode": "dedicated",
                                     "timezone": "UTC", "refresh_seconds": "60"})
            con.commit()
            tzs = {r[0] for r in con.execute("SELECT timezone FROM person")}
        self.assertEqual(tzs, {"America/Los_Angeles"})

    # C2
    def test_unknown_person_falls_back_and_empty_roster_hides_forms(self) -> None:
        report = self.report(999)
        self.assertEqual(report["person"]["id"], self.pid)
        self.assertIsNone(self.report(999, fallback=False)["person"])
        empty = ryd.init_workspace(Path(self.tmp.name) / "empty")
        with ryd.connect(empty, readonly=False) as con:
            html = ryd.render_roster(ryd.load_report(con, 7, fallback=True))
        self.assertNotIn('name="person_id"', html)
        self.assertNotIn('name="action" value="add_ident"', html)
        self.assertIn("Add a primary person first", html)

    def test_set_consent_for_missing_person_raises(self) -> None:
        with self.connect() as con:
            for pid in ("0", "9999"):
                with self.assertRaises(ValueError):
                    ryd.apply_roster_post(con, {"action": "set_consent", "person_id": pid, "consent_basis": "self"})

    # C3
    def test_flash_cannot_spoof_success(self) -> None:
        self.assertEqual(ryd.flash_text({"ok": ["Saved."]}), "Saved.")
        self.assertEqual(ryd.flash_text({"ok": ["Identity verified and filed"]}), "")
        err = ryd.flash_text({"err": ["Identity verified and filed" + "x" * 500]})
        self.assertTrue(err.startswith("Error: "))
        self.assertLessEqual(len(err), 170)
        self.assertEqual(ryd.flash_text({}), "")

    # C4
    def test_consent_options_follow_relationship(self) -> None:
        def options(person_id):
            html = ryd.render_roster(self.report(person_id))
            block = html[html.index('name="consent_basis"'):].split("</select>")[0]
            return block
        primary = options(self.pid)
        self.assertIn('value="self"', primary)
        self.assertNotIn("unconfirmed", primary)
        self.assertNotIn("parent_of_minor", primary)
        child = options(self.kid)
        self.assertNotIn('value="self"', child)
        self.assertIn("parent_of_minor", child)

    def test_bad_ids_give_invalid_id_message(self) -> None:
        with self.connect() as con:
            for fields in (
                {"action": "add_ident", "person_id": "abc", "value": "x"},
                {"action": "delete_ident", "ident_id": "1.5"},
                {"action": "toggle_scan", "ident_id": ""},
                {"action": "set_consent", "person_id": "zz"},
            ):
                with self.assertRaisesRegex(ValueError, "Invalid id."):
                    ryd.apply_roster_post(con, fields)

    # E1
    def test_static_export_has_no_root_relative_links(self) -> None:
        html = ryd.render_html(self.report(), live=False)
        self.assertNotIn('href="/', html)
        self.assertIn('href="/', ryd.render_html(self.report(), live=True))

    # A2
    def test_hero_mode_shows_no_identifiers(self) -> None:
        with self.connect() as con:
            ryd.add_identifier(con, self.pid, "maid", "synthetic-maiden-name")
            ryd.add_identifier(con, self.pid, "address", "123 Synthetic Street")
            ryd.add_identifier(con, self.pid, "phone", "555-010-0199")
            con.commit()
        report = self.report()
        normal = ryd.render_html(report, live=True)
        self.assertIn("synthetic-maiden-name", normal)
        hero = ryd.render_html(report, live=True, hero=True)
        for secret in ("synthetic-maiden-name", "123 Synthetic Street", "555-010-0199"):
            self.assertNotIn(secret, hero)

    def test_static_export_shows_no_identifiers(self) -> None:
        secrets = {
            "address": "100 Synthetic Export Street",
            "email": "synthetic.export@example.invalid",
            "phone": "555-010-0177",
            "maid": "synthetic-export-maiden",
            "alias": "Synthetic Export Alias",
            "city": "Syntheticville",
        }
        with self.connect() as con:
            for kind, value in secrets.items():
                ryd.add_identifier(con, self.pid, kind, value)
            con.commit()
        self.assertIn("synthetic-export-maiden", ryd.render_html(self.report(), live=True))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ryd.cmd_export(argparse.Namespace(workspace=self.workspace, out=None)), 0)
        html = (self.workspace / "exports" / "report.html").read_text(encoding="utf-8")
        self.assertNotIn('class="sub idents"', html)
        for secret in secrets.values():
            self.assertNotIn(secret, html)

    # A3
    def test_unmanageable_identifier_kinds_not_shown_in_header(self) -> None:
        with self.connect() as con:
            con.execute(
                "INSERT INTO identifier (person_id, kind, value, normalized, scan)"
                " VALUES (?, 'username', 'synthetic_handle', 'synthetic_handle', 1)",
                (self.pid,),
            )
            ryd.add_identifier(con, self.pid, "alias", "Synthetic Alias")
            con.commit()
        report = self.report()
        html = ryd.render_html(report, live=True)
        self.assertNotIn("synthetic_handle", html)
        self.assertIn("Synthetic Alias", html)



if __name__ == "__main__":
    unittest.main()
