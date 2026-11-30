# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Search-pack consent gating, CSV formula escaping and the household roster rules."""

from __future__ import annotations

import contextlib
import csv
import io
import sqlite3
import unittest

import test_ryd as support

ryd = support.ryd
add_primary = support.add_primary


class RosterCase(support.WorkspaceCase):
    """A workspace with one primary person and helpers for adding household members."""

    def setUp(self) -> None:
        super().setUp()
        self.con = self.connect()
        self.primary = add_primary(self.con, name="Prime Subject")

    def tearDown(self) -> None:
        self.con.close()
        super().tearDown()

    def member(self, name: str, *, consent: str = "authorized_agent", relationship: str = "spouse",
               email: str | None = "member@example.test") -> int:
        pid = ryd.add_family_member(
            self.con, {"legal_name": name, "relationship": relationship, "consent_basis": consent}
        )
        if email:
            ryd.add_identifier(self.con, pid, "email", email)
        return pid

    def row(self, pid: int) -> sqlite3.Row:
        return self.con.execute("SELECT * FROM person WHERE id = ?", (pid,)).fetchone()

    def post(self, **fields: str) -> str:
        return ryd.apply_roster_post(self.con, {k: str(v) for k, v in fields.items()})


class PackConsentTests(RosterCase):
    def run_pack(self, *extra: str) -> tuple[int, list[str], str]:
        self.con.commit()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ryd.main(["pack", "--workspace", str(self.workspace), *extra])
        lines = [ln for ln in out.getvalue().splitlines() if not ln.startswith("# dead-url")]
        return code, lines, err.getvalue()

    def household(self) -> dict[str, int]:
        ids = {
            "good": self.member("Gina Goodmember", email="good@example.test"),
            "spouse": self.member("Sam Zzinactive", email="inactive@example.test"),
            "child": self.member("Kid Zzincomplete", consent="parent_of_minor", relationship="child", email=None),
            "pending": self.member("Pat Zzunconfirmed", consent="unconfirmed", email="pending@example.test"),
        }
        self.con.execute("UPDATE person SET active = 0 WHERE id = ?", (ids["spouse"],))
        return ids

    def test_only_active_consented_complete_people_are_searched(self) -> None:
        self.household()
        code, lines, err = self.run_pack()
        text = "\n".join(lines)
        self.assertEqual(code, 0)
        self.assertIn("Prime Subject", text)
        self.assertIn("Gina Goodmember", text)
        for name in ("Zzinactive", "Zzincomplete", "Zzunconfirmed"):
            with self.subTest(name=name):
                self.assertNotIn(name, text)
        self.assertIn("# skip Pat Zzunconfirmed (unconfirmed consent)", err)
        self.assertIn("# skip Kid Zzincomplete (intake incomplete)", err)
        self.assertNotIn("Zzinactive", err)

    def test_every_included_person_gets_queries_and_a_header(self) -> None:
        ids = self.household()
        _, lines, _ = self.run_pack()
        headers = [ln for ln in lines if ln.startswith("# ") and not ln.startswith("# keep")]
        self.assertEqual(headers, [
            f"# {self.primary} Prime Subject (self)",
            f"# {ids['good']} Gina Goodmember (spouse)",
        ])
        queries = [ln for ln in lines if not ln.startswith("#")]
        self.assertIn('"Prime Subject"', queries)
        self.assertIn('"Gina Goodmember"', queries)

    def test_person_id_filters_to_one_person(self) -> None:
        ids = self.household()
        _, lines, _ = self.run_pack("--person-id", str(ids["good"]))
        text = "\n".join(lines)
        self.assertIn("Gina Goodmember", text)
        self.assertNotIn("Prime Subject", text)

    def test_person_id_cannot_unlock_a_gated_person(self) -> None:
        ids = self.household()
        for key in ("spouse", "child", "pending"):
            with self.subTest(person=key):
                code, lines, _ = self.run_pack("--person-id", str(ids[key]))
                self.assertEqual(code, 0)
                self.assertEqual(lines, [])

    def test_unknown_person_id_prints_nothing(self) -> None:
        self.household()
        code, lines, _ = self.run_pack("--person-id", "9999")
        self.assertEqual((code, lines), (0, []))

    def test_keep_entries_are_listed_but_never_searched(self) -> None:
        ryd.add_identifier(self.con, self.primary, "keep_host", "https://www.LinkedIn.com/in/test")
        ryd.add_identifier(self.con, self.primary, "keep_url", "https://example.test/mine/")
        _, lines, _ = self.run_pack()
        self.assertIn("# keep keep_host https://www.LinkedIn.com/in/test", lines)
        self.assertIn("# keep keep_url https://example.test/mine/", lines)
        queries = [ln for ln in lines if not ln.startswith("#")]
        self.assertTrue(queries)
        self.assertFalse(any("linkedin" in q.lower() or "example.test/mine" in q for q in queries))

    def test_paused_prints_no_queries_and_succeeds(self) -> None:
        self.con.commit()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ryd.main(["settings", "--workspace", str(self.workspace), "--paused", "1"]), 0)
        code, lines, err = self.run_pack()
        self.assertEqual(code, 0)
        self.assertEqual(lines, [])
        self.assertIn("paused=1", err)
        with contextlib.redirect_stdout(io.StringIO()):
            ryd.main(["settings", "--workspace", str(self.workspace), "--paused", "0"])
        _, lines, _ = self.run_pack()
        self.assertTrue(lines)

    def test_incomplete_primary_blocks_the_whole_pack(self) -> None:
        self.member("Gina Goodmember", email="good@example.test")
        self.con.execute("UPDATE person SET intake_complete = 0 WHERE id = ?", (self.primary,))
        code, lines, err = self.run_pack()
        self.assertEqual((code, lines), (1, []))
        self.assertIn("primary intake is incomplete", err)

    def test_missing_primary_blocks_the_whole_pack(self) -> None:
        self.member("Gina Goodmember", email="good@example.test")
        self.con.execute("UPDATE person SET relationship = 'other' WHERE id = ?", (self.primary,))
        code, lines, _ = self.run_pack()
        self.assertEqual((code, lines), (1, []))

    def test_paused_identifier_is_not_searched(self) -> None:
        ryd.add_identifier(self.con, self.primary, "alias", "Zzpaused Alias")
        iid = self.con.execute("SELECT id FROM identifier WHERE value = 'Zzpaused Alias'").fetchone()[0]
        self.post(action="toggle_scan", ident_id=iid)
        _, lines, _ = self.run_pack()
        self.assertFalse(any("Zzpaused" in ln for ln in lines))
        self.post(action="toggle_scan", ident_id=iid)
        _, lines, _ = self.run_pack()
        self.assertTrue(any("Zzpaused" in ln for ln in lines))


class SpreadsheetSafeTests(RosterCase):
    def test_formula_prefixes_are_neutralised(self) -> None:
        for raw in ("=1+1", "+1", "-1", "@SUM(A1)", "\t=1", "\r=1", " =1", "  @x", "\n+1"):
            with self.subTest(raw=raw):
                self.assertEqual(ryd.spreadsheet_safe(raw), "'" + raw)

    def test_ordinary_values_are_untouched(self) -> None:
        for raw in ("hello", "a=b", "1+1", "x-1", "me@example.test", "'=quoted", "", " plain"):
            with self.subTest(raw=raw):
                self.assertEqual(ryd.spreadsheet_safe(raw), raw)
        self.assertEqual(ryd.spreadsheet_safe(None), "")
        self.assertEqual(ryd.spreadsheet_safe(42), "42")

    def test_evidence_csv_neutralises_each_formula_character(self) -> None:
        for index, payload in enumerate(("=A1", "+A1", "-A1", "@A1", "ok")):
            self.con.execute(
                "INSERT INTO action_log (person_id, actor, action, result, occurred_at_utc, occurred_at_local)"
                " VALUES (?, 'agent', ?, ?, ?, 'local')",
                (self.primary, f"act-{index}", payload, f"2026-01-01T00:00:0{index}Z"),
            )
        rows = list(csv.DictReader(io.StringIO(ryd.render_evidence_csv(self.con))))
        self.assertEqual([r["result"] for r in rows], ["'=A1", "'+A1", "'-A1", "'@A1", "ok"])

    def test_evidence_csv_neutralises_person_and_url_columns(self) -> None:
        pid = self.member("=Evil Name", email="evil@example.test")
        self.con.execute(
            "INSERT INTO action_log (person_id, actor, action, listing_url, occurred_at_utc, occurred_at_local)"
            " VALUES (?, 'agent', 'a', '@https://example.test/x', '2026-01-01T00:00:00Z', 'local')",
            (pid,),
        )
        (row,) = list(csv.DictReader(io.StringIO(ryd.render_evidence_csv(self.con, pid))))
        self.assertEqual(row["person"], "'=Evil Name")
        self.assertEqual(row["listing_url"], "'@https://example.test/x")


class RosterRuleTests(RosterCase):
    def test_self_consent_cannot_be_set_on_a_non_self_person(self) -> None:
        pid = self.member("Sam Spouse", consent="unconfirmed")
        with self.assertRaisesRegex(ValueError, "primary subject"):
            self.post(action="set_consent", person_id=pid, consent_basis="self")
        self.assertEqual(self.row(pid)["consent_basis"], "unconfirmed")

    def test_self_consent_is_allowed_on_the_primary(self) -> None:
        self.post(action="set_consent", person_id=self.primary, consent_basis="self")
        self.assertEqual(self.row(self.primary)["consent_basis"], "self")

    def test_set_consent_accepts_real_values_and_downgrades_junk(self) -> None:
        pid = self.member("Sam Spouse", consent="unconfirmed")
        self.post(action="set_consent", person_id=pid, consent_basis="authorized_agent")
        self.assertEqual(self.row(pid)["consent_basis"], "authorized_agent")
        self.post(action="set_consent", person_id=pid, consent_basis="whatever")
        self.assertEqual(self.row(pid)["consent_basis"], "unconfirmed")

    def test_unknown_roster_action_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unknown roster action"):
            self.post(action="drop_tables")

    def test_add_family_member_downgrades_invalid_consent(self) -> None:
        for raw in ("self", "bogus", "", "SELF"):
            with self.subTest(consent=raw):
                pid = ryd.add_family_member(
                    self.con, {"legal_name": f"Member {raw or 'blank'}", "relationship": "child", "consent_basis": raw}
                )
                self.assertEqual(self.row(pid)["consent_basis"], "unconfirmed")

    def test_add_family_member_keeps_valid_consent_and_defaults(self) -> None:
        for consent in ("parent_of_minor", "authorized_agent", "unconfirmed"):
            with self.subTest(consent=consent):
                pid = ryd.add_family_member(
                    self.con, {"legal_name": f"Member {consent}", "relationship": "child", "consent_basis": consent}
                )
                self.assertEqual(self.row(pid)["consent_basis"], consent)
        missing = ryd.add_family_member(self.con, {"legal_name": "No Consent Field"})
        self.assertEqual(self.row(missing)["consent_basis"], "unconfirmed")

    def test_add_family_member_cannot_create_a_second_self(self) -> None:
        for rel in ("self", "nonsense"):
            with self.subTest(relationship=rel):
                pid = ryd.add_family_member(self.con, {"legal_name": f"Rel {rel}", "relationship": rel})
                self.assertEqual(self.row(pid)["relationship"], "other")

    def test_new_member_inherits_residency_and_starts_incomplete(self) -> None:
        pid = ryd.add_family_member(self.con, {"legal_name": "Kid Member", "relationship": "child",
                                               "consent_basis": "parent_of_minor"})
        row = self.row(pid)
        self.assertEqual((row["residency_country"], row["residency_region"]), ("US", "CA"))
        self.assertEqual(row["intake_complete"], 0)
        self.assertEqual(row["active"], 1)

    def test_blank_family_name_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "Name required"):
            ryd.add_family_member(self.con, {"legal_name": "   ", "relationship": "child"})

    def test_one_verify_email_cannot_be_on_two_people(self) -> None:
        first = self.member("First Member", email="shared@example.test")
        second = self.member("Second Member", email=None)
        with self.assertRaisesRegex(ValueError, "already on another roster person"):
            ryd.add_identifier(self.con, second, "email", "shared@example.test")
        with self.assertRaisesRegex(ValueError, "already on another roster person"):
            ryd.add_identifier(self.con, second, "email", "  SHARED@Example.Test ")
        with self.assertRaisesRegex(ValueError, "Already on this person"):
            ryd.add_identifier(self.con, first, "email", "shared@example.test")
        owners = [r[0] for r in self.con.execute(
            "SELECT person_id FROM identifier WHERE kind = 'email' AND normalized = 'shared@example.test'")]
        self.assertEqual(owners, [first])

    def test_same_value_of_another_kind_is_not_an_email_clash(self) -> None:
        first = self.member("First Member", email=None)
        second = self.member("Second Member", email=None)
        ryd.add_identifier(self.con, first, "alias", "shared alias")
        ryd.add_identifier(self.con, second, "alias", "shared alias")

    def test_twelve_person_household_cap(self) -> None:
        for n in range(ryd.MAX_PEOPLE - 1):
            self.member(f"Member {n}", email=None)
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM person").fetchone()[0], 12)
        with self.assertRaisesRegex(ValueError, "cap is 12"):
            ryd.add_family_member(self.con, {"legal_name": "One Too Many"})
        self.assertEqual(self.con.execute("SELECT COUNT(*) FROM person").fetchone()[0], 12)

    def test_forty_identifier_cap_per_person(self) -> None:
        for n in range(ryd.MAX_IDENTS - 1):  # the primary already has its name
            ryd.add_identifier(self.con, self.primary, "alias", f"alias-{n}")
        self.assertEqual(
            self.con.execute("SELECT COUNT(*) FROM identifier WHERE person_id = ?", (self.primary,)).fetchone()[0], 40
        )
        with self.assertRaisesRegex(ValueError, "Cap is 40"):
            ryd.add_identifier(self.con, self.primary, "alias", "alias-overflow")
        other = self.member("Other Member", email=None)
        ryd.add_identifier(self.con, other, "alias", "alias-overflow")  # the cap is per person

    def test_blank_and_duplicate_identifiers_are_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "value required"):
            ryd.add_identifier(self.con, self.primary, "alias", "   ")
        ryd.add_identifier(self.con, self.primary, "alias", "Some Alias")
        with self.assertRaisesRegex(ValueError, "Already on this person"):
            ryd.add_identifier(self.con, self.primary, "alias", " some  ALIAS ")


class FamilyIntakeTests(RosterCase):
    def complete(self, pid: int) -> int:
        return int(self.row(pid)["intake_complete"])

    def test_intake_needs_an_email_and_a_delegating_consent(self) -> None:
        cases = (
            # consent, with_email, expected
            ("parent_of_minor", True, 1),
            ("authorized_agent", True, 1),
            ("parent_of_minor", False, 0),
            ("authorized_agent", False, 0),
            ("unconfirmed", True, 0),
            ("unconfirmed", False, 0),
        )
        for n, (consent, with_email, expected) in enumerate(cases):
            with self.subTest(consent=consent, email=with_email):
                pid = self.member(f"Case {n}", consent=consent, relationship="child",
                                  email=f"case{n}@example.test" if with_email else None)
                self.assertEqual(self.complete(pid), expected)

    def test_consent_that_is_not_delegated_never_completes_intake(self) -> None:
        pid = self.member("Odd Consent", email="odd@example.test")
        self.con.execute("UPDATE person SET consent_basis = 'self' WHERE id = ?", (pid,))
        ryd.refresh_family_intake(self.con, pid)
        self.assertEqual(self.complete(pid), 0)

    def test_roster_actions_recompute_intake(self) -> None:
        # a child, so parent_of_minor stays valid if relationship/consent pairing is enforced (another PR)
        pid = self.member("Flip Flop", consent="unconfirmed", email="flip@example.test", relationship="child")
        self.assertEqual(self.complete(pid), 0)
        self.post(action="set_consent", person_id=pid, consent_basis="authorized_agent")
        self.assertEqual(self.complete(pid), 1)
        self.post(action="set_consent", person_id=pid, consent_basis="unconfirmed")
        self.assertEqual(self.complete(pid), 0)
        self.post(action="set_consent", person_id=pid, consent_basis="parent_of_minor")
        self.assertEqual(self.complete(pid), 1)
        email_id = self.con.execute(
            "SELECT id FROM identifier WHERE person_id = ? AND kind = 'email'", (pid,)).fetchone()[0]
        self.post(action="delete_ident", ident_id=email_id)
        self.assertEqual(self.complete(pid), 0)

    def test_primary_intake_flag_is_never_recomputed(self) -> None:
        self.assertEqual(self.complete(self.primary), 1)  # complete without any email
        ryd.refresh_family_intake(self.con, self.primary)
        self.assertEqual(self.complete(self.primary), 1)
        self.con.execute("UPDATE person SET intake_complete = 0 WHERE id = ?", (self.primary,))
        ryd.add_identifier(self.con, self.primary, "email", "prime@example.test")
        self.assertEqual(self.complete(self.primary), 0)

    def test_missing_person_is_a_no_op(self) -> None:
        ryd.refresh_family_intake(self.con, 9999)


class IdentifierScanTests(RosterCase):
    def scan(self, pid: int, kind: str) -> list[int]:
        return [r[0] for r in self.con.execute(
            "SELECT scan FROM identifier WHERE person_id = ? AND kind = ?", (pid, kind))]

    def test_keep_kinds_are_added_unscanned(self) -> None:
        ryd.add_identifier(self.con, self.primary, "keep_host", "linkedin.com")
        ryd.add_identifier(self.con, self.primary, "keep_url", "https://example.test/profile")
        self.assertEqual(self.scan(self.primary, "keep_host"), [0])
        self.assertEqual(self.scan(self.primary, "keep_url"), [0])

    def test_other_kinds_are_added_scanned(self) -> None:
        for kind, value in (("alias", "A. Lias"), ("phone", "(404) 555-0100"), ("email", "p@example.test"),
                            ("address", "1 Example Way"), ("city", "Exampleville")):
            with self.subTest(kind=kind):
                ryd.add_identifier(self.con, self.primary, kind, value)
                self.assertEqual(self.scan(self.primary, kind), [1])
        self.assertEqual(self.scan(self.primary, "name"), [1])

    def test_unknown_kind_becomes_other_and_is_scanned(self) -> None:
        ryd.add_identifier(self.con, self.primary, "mystery", "thing")
        self.assertEqual(self.scan(self.primary, "other"), [1])


class ForeignKeyTests(support.WorkspaceCase):
    def test_foreign_keys_are_enforced_on_every_connection(self) -> None:
        for readonly in (False, True):
            with self.subTest(readonly=readonly):
                with self.connect(readonly=readonly) as con:
                    self.assertEqual(con.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_identifier_for_a_missing_person_is_rejected(self) -> None:
        with self.connect() as con:
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute(
                    "INSERT INTO identifier (person_id, kind, value, normalized) VALUES (9999, 'alias', 'x', 'x')"
                )

    def test_person_with_history_cannot_be_deleted(self) -> None:
        with self.connect() as con:
            pid = add_primary(con)
            con.commit()
            with self.assertRaises(sqlite3.IntegrityError):
                con.execute("DELETE FROM person WHERE id = ?", (pid,))


if __name__ == "__main__":
    unittest.main()
