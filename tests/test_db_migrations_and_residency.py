# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Wave 4b regressions: DB migrations, residency revocation, allowlist/SerpApi, and universal templates."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

import test_laws as law_base
import test_ryd as support

ryd = support.ryd
laws = law_base.laws
PACKS = law_base.PACKS
TODAY = date(2026, 10, 29)


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class MigrationAndViewTests(support.WorkspaceCase):
    def test_legacy_privacy_request_gets_filing_columns(self) -> None:
        with self.connect() as con:
            con.execute("PRAGMA foreign_keys = OFF")
            con.execute("DROP TABLE privacy_request_clock")
            con.execute("DROP TABLE broker_reply")
            con.execute("DROP TABLE broker_case")
            con.execute("DROP TABLE privacy_request")
            con.execute(
                """
                CREATE TABLE privacy_request (
                  id INTEGER PRIMARY KEY,
                  person_id INTEGER NOT NULL REFERENCES person(id),
                  broker_id INTEGER NOT NULL REFERENCES broker(id),
                  attestation_id INTEGER REFERENCES residency_attestation(id),
                  kind TEXT NOT NULL DEFAULT 'request',
                  parent_request_id INTEGER REFERENCES privacy_request(id),
                  region TEXT NOT NULL,
                  pack_id TEXT NOT NULL,
                  pack_version TEXT NOT NULL,
                  law_version TEXT,
                  universal INTEGER NOT NULL,
                  selection_reason TEXT NOT NULL,
                  rights TEXT NOT NULL,
                  sender TEXT NOT NULL,
                  template_id TEXT NOT NULL,
                  rendered_text TEXT NOT NULL,
                  rendered_sha256 TEXT NOT NULL,
                  assumptions TEXT NOT NULL,
                  created_at_utc TEXT NOT NULL,
                  received_on TEXT,
                  extended_on TEXT,
                  closed_on TEXT
                )
                """
            )
            con.execute("PRAGMA foreign_keys = ON")
            con.commit()
            ryd.migrate(con)
            cols = ryd.table_cols(con, "privacy_request")
            self.assertTrue({"filing_mode", "filing_authority_id", "inbox"} <= cols)
            pid = support.add_primary(con)
            ryd.record_attestation(con, pid, "CA", "2026-10-01")
            out = ryd.create_law_request(con, pid, "Acme Data", rights=["delete"], today=TODAY, packs=PACKS)
            self.assertGreater(out["id"], 0)

    def test_legacy_drop_filed_config_backfills_once_and_does_not_revert(self) -> None:
        with self.connect() as con:
            ryd.seed_demo(con)
            self.assertIsNone(
                con.execute("SELECT value FROM config WHERE key = 'drop_filed'").fetchone()
            )
            con.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('drop_filed', '1')")
            con.commit()
            ryd.migrate(con)
            self.assertIsNone(
                con.execute("SELECT value FROM config WHERE key = 'drop_filed'").fetchone()
            )
            ryd.update_person(con, 1, drop_filed=0)
            con.commit()
            ryd.migrate(con)
            drop_val = con.execute("SELECT drop_filed FROM person WHERE id = 1").fetchone()[0]
            self.assertEqual(drop_val, 0)

    def test_rebuild_table_restores_indexes_and_cleans_up_on_error(self) -> None:
        sql = ryd.SCHEMA.read_text(encoding="utf-8")
        with self.connect() as con:
            ryd.rebuild_table(con, sql, "clock")
            idx = {r[1] for r in con.execute("PRAGMA index_list(clock)")}
            self.assertTrue({"idx_clock_due", "idx_clock_person"} <= idx)
            self.assertEqual(con.execute("PRAGMA foreign_keys").fetchone()[0], 1)

            # Force INSERT failure during rebuild (invalid status fails CHECK constraint).
            pid = support.add_primary(con)
            con.execute("PRAGMA ignore_check_constraints = ON")
            con.execute(
                "INSERT INTO clock (person_id, kind, started_at_utc, due_at_utc, status) "
                "VALUES (?, 'rescan', '2026-01-01T00:00:00Z', '2026-02-01T00:00:00Z', 'broken_status')",
                (pid,),
            )
            con.execute("PRAGMA ignore_check_constraints = OFF")
            con.commit()
            with self.assertRaises(sqlite3.IntegrityError):
                ryd.rebuild_table(con, sql, "clock")
            self.assertEqual(con.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            leaked = con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='clock_new'"
            ).fetchone()
            self.assertIsNone(leaked)

    def test_open_clocks_broker_fallback_overdue_status_and_chronological_sort(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            lid = ryd.add_listing(con, pid, "ChronoBroker", "https://chrono.example/p/1")
            # Listing-linked clock with NULL c.broker_id, later instant but earlier lexicographical string.
            con.execute(
                "INSERT INTO clock (person_id, listing_id, broker_id, kind, started_at_utc, due_at_utc, status) "
                "VALUES (?, ?, NULL, 'site_window', '2026-10-01T00:00:00Z', '2099-05-01T22:00:00-05:00', 'open')",
                (pid, lid),
            )
            # Earlier UTC instant (2099-05-02T01:00:00Z < 2099-05-02T03:00:00Z).
            con.execute(
                "INSERT INTO clock (person_id, listing_id, broker_id, kind, started_at_utc, due_at_utc, status) "
                "VALUES (?, ?, NULL, 'site_window', '2026-10-01T00:00:00Z', '2099-05-02T01:00:00Z', 'open')",
                (pid, lid),
            )
            # Unparseable date with explicit status='overdue'.
            con.execute(
                "INSERT INTO clock (person_id, kind, started_at_utc, due_at_utc, status) "
                "VALUES (?, 'rescan', '2026-10-01T00:00:00Z', 'not-a-date', 'overdue')",
                (pid,),
            )
            con.commit()
            vrows = [dict(r) for r in con.execute("SELECT * FROM v_open_clocks")]
            self.assertEqual(vrows[0]["due_at_utc"], "2099-05-02T01:00:00Z")
            self.assertEqual(vrows[1]["due_at_utc"], "2099-05-01T22:00:00-05:00")
            self.assertEqual(vrows[0]["broker"], "ChronoBroker")
            self.assertEqual(vrows[2]["is_overdue"], 1)

            rep = ryd.load_report(con, pid)
            self.assertEqual(rep["open_clocks"][0]["due_at_utc"], "2099-05-02T01:00:00Z")
            self.assertEqual(rep["open_clocks"][1]["due_at_utc"], "2099-05-01T22:00:00-05:00")
            self.assertEqual(rep["next_due"], "2099-05-02T01:00:00Z")

    def test_connect_closes_connection_when_pragma_fails(self) -> None:
        closed = []
        orig_close = ryd.ClosingConnection.close

        def track_close(self_con):
            closed.append(True)
            orig_close(self_con)

        with mock.patch.object(ryd.ClosingConnection, "execute", side_effect=sqlite3.DatabaseError("boom")), \
                mock.patch.object(ryd.ClosingConnection, "close", track_close):
            with self.assertRaises(sqlite3.DatabaseError):
                ryd.connect(self.db, readonly=False)
        self.assertEqual(closed, [True])


class ResidencyAndValidationTests(support.WorkspaceCase):
    def test_update_person_revokes_attestation_on_country_or_region_change(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con, name="Mover Person")
            ryd.record_attestation(con, pid, "CA", "2026-10-01")
            self.assertEqual(ryd.current_attestation(con, pid)["region"], "CA")

            ryd.update_person(con, pid, region="GA")
            self.assertIsNone(ryd.current_attestation(con, pid))
            plan_ga = ryd.plan_law_request(con, pid, rights=["delete"], today=TODAY, packs=PACKS)
            self.assertTrue(plan_ga["universal"])
            self.assertEqual(plan_ga["region"], "GA")

            ryd.update_person(con, pid, region="CA")
            ryd.record_attestation(con, pid, "CA", "2026-10-01")
            ryd.update_person(con, pid, country="GB")
            self.assertIsNone(ryd.current_attestation(con, pid))
            with self.assertRaisesRegex(ValueError, "non-US"):
                ryd.plan_law_request(con, pid, rights=["delete"], today=TODAY, packs=PACKS)

    def test_primary_email_addition_completes_guardian_minor_intake(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            kid = ryd.add_family_member(
                con, {"legal_name": "Minor Kid", "relationship": "child", "consent_basis": "parent_of_minor"}
            )
            ryd.record_filer(con, kid, mode="guardian")
            self.assertEqual(
                con.execute("SELECT intake_complete FROM person WHERE id = ?", (kid,)).fetchone()[0], 0
            )
            ryd.add_identifier(con, pid, "email", "parent@example.com")
            self.assertEqual(
                con.execute("SELECT intake_complete FROM person WHERE id = ?", (kid,)).fetchone()[0], 1
            )

    def test_us_family_member_explicit_country_requires_region_when_none_to_inherit(self) -> None:
        with self.connect() as con:
            with self.assertRaisesRegex(ValueError, "--region"):
                ryd.add_family_member(
                    con,
                    {
                        "legal_name": "Bob Example",
                        "relationship": "spouse",
                        "consent_basis": "authorized_agent",
                        "residency_country": "US",
                    },
                )

    def test_validation_hygiene_tz_region_cadence_email_url_and_phone(self) -> None:
        with mock.patch.object(ryd.zoneinfo, "available_timezones", return_value=set()):
            self.assertFalse(ryd.valid_timezone("UTC\x1b[31m"))
            self.assertFalse(ryd.valid_timezone("America/New\nYork"))
            self.assertFalse(ryd.valid_timezone("UTC\x00"))
        self.assertEqual(ryd.normalize_timezone("GMT"), "UTC")

        for bad_cad in ("²", "²d", "²h"):
            with self.assertRaises(ValueError):
                ryd.parse_cadence(bad_cad)

        with self.connect() as con:
            con.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('cadence_hours', '7d')")
            con.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('anonymity_mode', 'bogus')")
            settings = ryd.get_settings(con)
            self.assertEqual(settings["cadence_hours"], "168")
            self.assertEqual(settings["anonymity_mode"], "dedicated")

            with self.assertRaises(ValueError):
                ryd.add_primary_person(con, "Canuck", country="CA", region="ON\x1b[31m")
            pid = ryd.add_primary_person(con, "Canuck", country="CA", region="ON")
            with self.assertRaises(ValueError):
                ryd.update_person(con, pid, region="QC\nINJECT")

            ryd.add_identifier(con, pid, "email", "jane\uff20example.com")
            self.assertEqual(ryd.person_inbox(con, pid), "jane@example.com")
            kid = ryd.add_family_member(
                con,
                {"legal_name": "Kid", "relationship": "child", "consent_basis": "parent_of_minor",
                 "residency_country": "CA", "residency_region": "ON"},
            )
            ryd.record_filer(con, kid, mode="guardian", inbox="guardian\uff20example.com")
            self.assertEqual(ryd.current_filer(con, kid)["inbox"], "guardian@example.com")

        with self.assertRaisesRegex(ValueError, "invalid port"):
            ryd.normalize_listing_url("https://example.com:0/profile")
        self.assertEqual(
            ryd.normalize_listing_url("https://example.com:443/profile"),
            "https://example.com/profile",
        )
        self.assertEqual(
            ryd.normalize_listing_url("http://example.com:80/profile"),
            "http://example.com/profile",
        )
        # Single-digit junk phone must not produce a bare "1" search query.
        self.assertEqual(ryd.scan_pack([{"kind": "phone", "value": "a1", "scan": 1}]), [])


class AllowlistAndSerpBudgetTests(support.WorkspaceCase):
    def test_keep_url_schemeless_keep_host_subdomain_and_query_scheme(self) -> None:
        self.assertEqual(
            ryd.normalize_ident("keep_host", "example.com/r?u=https://other.com"),
            "example.com",
        )
        idents = [
            {"kind": "name", "value": "Jane Doe", "scan": 1},
            {"kind": "keep_url", "value": "linkedin.com/in/jane", "scan": 0},
            {"kind": "keep_host", "value": "personal.example", "scan": 0},
        ]

        def opener(req, timeout=0):
            body = {"organic_results": [
                {"link": "https://linkedin.com/in/jane/", "title": "keep1", "snippet": ""},
                {"link": "http://linkedin.com/in/jane", "title": "keep2", "snippet": ""},
                {"link": "https://sub.personal.example/bio", "title": "keep3", "snippet": ""},
                {"link": "https://broker.example/jane", "title": "hit", "snippet": ""},
            ]}
            return FakeResp(json.dumps(body).encode())

        rows = ryd.serpapi_check(idents, ["google"], api_key="k", opener=opener)
        self.assertEqual([r["url"] for r in rows], ["https://broker.example/jane"])

    def test_serpapi_error_is_sanitized(self) -> None:
        def err_opener(req, timeout=0):
            return FakeResp(json.dumps({"error": "bad\x1b[31m\nkey"}).encode())

        with self.assertRaises(RuntimeError) as cm:
            ryd.serpapi_search("q", "google", "k", opener=err_opener)
        self.assertNotIn("\x1b", str(cm.exception))
        self.assertNotIn("\n", str(cm.exception))

    def test_serp_budget_dangling_symlink_fails_closed_and_reserve_shares_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "serpapi-usage.json"
            link.symlink_to(Path(tmp) / "does-not-exist.json")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                b = ryd.SerpBudget(link, cap=5, month="2026-10")
            self.assertEqual((b.used, b.left), (5, 0))
            with self.assertRaises(OSError):
                b.reserve()

            usage = Path(tmp) / "usage2.json"
            b1 = ryd.SerpBudget(usage, cap=2, month="2026-10")
            b2 = ryd.SerpBudget(usage, cap=2, month="2026-10")
            self.assertTrue(b1.reserve())
            self.assertTrue(b2.reserve())
            self.assertFalse(b1.reserve())
            self.assertFalse(b2.reserve())
            self.assertEqual(json.loads(usage.read_text(encoding="utf-8"))["used"], 2)
            # Atomic write leaves no stray .tmp files.
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_cmd_serp_check_rejects_unknown_person_before_account_call(self) -> None:
        with self.connect() as con:
            support.add_primary(con)
            con.commit()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(ryd, "serpapi_account_left") as acct, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ryd.main(["serp-check", "--workspace", str(self.workspace), "--serpapi", "--person-id", "999"])
        self.assertEqual(rc, 1)
        self.assertIn("no person 999", err.getvalue())
        acct.assert_not_called()


class UniversalTemplatesAndLawsEdgeTests(support.WorkspaceCase):
    def test_universal_access_only_does_not_demand_deletion(self) -> None:
        sel = laws.select_pack(PACKS, "NY", on=TODAY, today=TODAY, attested=False)
        for sender in ("self", "agent"):
            with self.subTest(sender=sender):
                _, text = laws.render_request(
                    sel, controller="Acme Data", name="Demo Person", rights=["access"], sender=sender
                )
                self.assertNotIn("Request to delete", text)
                self.assertNotIn("delete the personal information", text.lower())
                self.assertIn("give me access to it" if sender == "self" else "give the person access to it", text)

    def test_render_appeal_validates_sender_region_and_date(self) -> None:
        co = PACKS["us-co"]
        with self.assertRaises(laws.LawError):
            laws.render_appeal(co, "CO", controller="X", name="Y", received_on="2026-11-02", sender="BOGUS")
        with self.assertRaises(laws.LawError):
            laws.render_appeal(co, "ZZ", controller="X", name="Y", received_on="2026-11-02", sender="self")
        with self.assertRaises(laws.LawError):
            laws.render_appeal(co, "CO", controller="X", name="Y", received_on="not-a-date", sender="self")

    def test_add_days_negative_business_and_nested_appeal_assumptions(self) -> None:
        # Monday 2026-11-02 minus 1 business day is Friday 2026-10-30.
        self.assertEqual(laws.add_days(date(2026, 11, 2), -1, "business"), date(2026, 10, 30))
        packs = copy.deepcopy(PACKS)
        packs["us-co"]["clocks"]["appeal"]["response"]["day_type"] = "business"
        sel = laws.select_pack(packs, "CO", on=TODAY, today=TODAY, attested=True)
        notes = laws.assumptions(sel, sender="self", controller_covered=False)
        self.assertTrue(any("federal holidays" in n for n in notes))

    def test_load_packs_rejects_duplicate_pack_id_and_validate_requires_appeal_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = copy.deepcopy(PACKS["us-co"])
            (Path(tmp) / "a.json").write_text(json.dumps(p), encoding="utf-8")
            (Path(tmp) / "b.json").write_text(json.dumps(p), encoding="utf-8")
            with self.assertRaisesRegex(laws.LawError, "duplicate"):
                laws.load_packs(Path(tmp))

        bad = copy.deepcopy(PACKS["us-ca"])
        del bad["templates"]["appeal"]
        errs = laws.validate_pack(bad, "us-ca.json")
        self.assertTrue(any("templates.appeal" in e for e in errs), errs)

    def test_pre_effective_receipt_and_future_close_date_rejected(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            ryd.record_attestation(con, pid, "CO", "2026-10-01")
            req = ryd.create_law_request(con, pid, "Acme Data", rights=["delete"], today=TODAY, packs=PACKS)
            with self.assertRaisesRegex(ValueError, "took effect"):
                ryd.law_request_event(con, req["id"], "received", "2020-01-01", packs=PACKS)
            ryd.law_request_event(con, req["id"], "received", "2026-10-15", packs=PACKS)
            con.commit()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ryd, "local_today", return_value=date(2026, 11, 1)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ryd.main([
                "law-event", "--workspace", str(self.workspace),
                "--request-id", str(req["id"]), "--event", "closed", "--date", "2099-01-01",
            ])
        self.assertEqual(rc, 1)
        self.assertIn("after 2026-11-01", err.getvalue())


if __name__ == "__main__":
    unittest.main()
