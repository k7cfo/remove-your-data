# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import time
import unittest

import test_ryd as support

ryd = support.ryd


class NormalizeTests(unittest.TestCase):
    def test_unicode_forms_collapse(self) -> None:
        nfc = "José Garcia"
        nfd = "José Garcia"
        self.assertEqual(ryd.normalize_ident("name", nfc), ryd.normalize_ident("name", nfd))
        self.assertEqual(
            ryd.normalize_ident("alias", "STRASSE"), ryd.normalize_ident("alias", "straße")
        )
        self.assertEqual(
            ryd.normalize_ident("email", "sam＠example.com"), "sam@example.com"
        )

    def test_phone_forms_collapse(self) -> None:
        want = "4045550100"
        for raw in ("404-555-0100", "(404) 555-0100", "+1 404 555 0100", "1-404-555-0100"):
            with self.subTest(raw=raw):
                self.assertEqual(ryd.normalize_ident("phone", raw), want)

    def test_phone_extension_is_not_part_of_the_number(self) -> None:
        for raw in ("404-555-0100 ext 5", "404-555-0100 x12", "404-555-0100, ext. 300"):
            with self.subTest(raw=raw):
                self.assertEqual(ryd.normalize_ident("phone", raw), "4045550100")

    def test_phone_hash_extension_is_cut(self) -> None:
        for raw in ("+1 404 555 0100 #12", "404-555-0100#9"):
            with self.subTest(raw=raw):
                self.assertEqual(ryd.normalize_ident("phone", raw), "4045550100")

    def test_phone_extension_strip_is_linear(self) -> None:
        # The old [\s,;]* prefix made this quadratic (7 s at 32 KB, reachable from POST /roster).
        for raw in (",;" * 16000 + "x1a", ",;" * 32000 + "x1a", " ;" * 16000 + "ext 1 a", "x1" * 16000 + "a"):
            with self.subTest(size=len(raw)):
                started = time.perf_counter()
                ryd.normalize_ident("phone", raw)
                elapsed = time.perf_counter() - started
                self.assertLess(elapsed, 0.5, f"{len(raw)} chars took {elapsed:.2f}s")

    def test_phone_extension_after_separators_is_still_cut(self) -> None:
        for raw in ("404-555-0100;ext 5", "404-555-0100,,x12", "404 555 0100 ; extension 7"):
            with self.subTest(raw=raw):
                self.assertEqual(ryd.normalize_ident("phone", raw), "4045550100")

    def test_unparseable_keep_value_does_not_raise(self) -> None:
        self.assertEqual(ryd.normalize_ident("keep_host", "["), "[")
        self.assertEqual(ryd.normalize_ident("keep_url", "["), "[")

    def test_keep_host_reduces_to_a_bare_host(self) -> None:
        for raw in (
            "example.com",
            "www.Example.com",
            "https://example.com/path",
            "https://example.com:8080/x",
            "example.com:8080",
            "user@example.com",
            "example.com.",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(ryd.normalize_ident("keep_host", raw), "example.com")

    def test_keep_host_with_no_host_normalizes_to_nothing(self) -> None:
        self.assertEqual(ryd.normalize_ident("keep_host", "https://"), "")


class IdentifierTests(support.WorkspaceCase):
    def test_unknown_person_is_not_reported_as_a_duplicate(self) -> None:
        with self.connect() as con:
            with self.assertRaisesRegex(ValueError, "No such person 99"):
                ryd.add_identifier(con, 99, "alias", "Foo")

    def test_duplicate_is_still_reported_as_a_duplicate(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            ryd.add_identifier(con, pid, "alias", "Foo")
            with self.assertRaisesRegex(ValueError, "Already on this person"):
                ryd.add_identifier(con, pid, "alias", "foo")

    def test_nfc_and_nfd_names_are_one_identifier(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            ryd.add_identifier(con, pid, "alias", "José")
            with self.assertRaisesRegex(ValueError, "Already on this person"):
                ryd.add_identifier(con, pid, "alias", "José")

    def test_keep_host_without_a_host_is_rejected(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            with self.assertRaisesRegex(ValueError, "normalize"):
                ryd.add_identifier(con, pid, "keep_host", "https://")

    def test_malformed_email_is_rejected_and_does_not_complete_intake(self) -> None:
        with self.connect() as con:
            pid = ryd.add_family_member(
                con,
                {"legal_name": "Sam Spouse", "relationship": "spouse", "consent_basis": "authorized_agent"},
            )
            with self.assertRaisesRegex(ValueError, "email"):
                ryd.add_identifier(con, pid, "email", "not an email")
            done = con.execute("SELECT intake_complete FROM person WHERE id = ?", (pid,)).fetchone()[0]
            self.assertEqual(done, 0)
            ryd.add_identifier(con, pid, "email", "sam@example.test")
            done = con.execute("SELECT intake_complete FROM person WHERE id = ?", (pid,)).fetchone()[0]
            self.assertEqual(done, 1)


class ConsentTests(support.WorkspaceCase):
    def test_parent_of_minor_needs_a_child(self) -> None:
        with self.connect() as con:
            with self.assertRaisesRegex(ValueError, "child"):
                ryd.add_family_member(
                    con,
                    {"legal_name": "Adult", "relationship": "spouse", "consent_basis": "parent_of_minor"},
                )
            pid = ryd.add_family_member(
                con,
                {"legal_name": "Kid", "relationship": "child", "consent_basis": "parent_of_minor"},
            )
            self.assertGreater(pid, 0)

    def test_set_consent_applies_the_same_rule_and_names_missing_people(self) -> None:
        with self.connect() as con:
            pid = ryd.add_family_member(
                con, {"legal_name": "Adult", "relationship": "spouse", "consent_basis": "authorized_agent"}
            )
            with self.assertRaisesRegex(ValueError, "child"):
                ryd.apply_roster_post(
                    con, {"action": "set_consent", "person_id": str(pid), "consent_basis": "parent_of_minor"}
                )
            with self.assertRaisesRegex(ValueError, "No such person 999"):
                ryd.apply_roster_post(
                    con, {"action": "set_consent", "person_id": "999", "consent_basis": "authorized_agent"}
                )


if __name__ == "__main__":
    unittest.main()
