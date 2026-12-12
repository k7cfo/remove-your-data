# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Wave 4c-2 tests: report card, recap ranking, digest completeness, sub-second delta, and PNG canvas polish."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

import test_ryd as support

ryd = support.ryd
rr = ryd._report_module()


class ReportPolishTests(unittest.TestCase):
    NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)

    def _base_report(self) -> dict:
        return {
            "generated_at": "2026-12-01T12:00:00Z",
            "person": {
                "id": 1, "legal_name": "Sam Example", "relationship": "self",
                "residency_country": "US", "residency_region": "CA",
                "cadence_hours": 168, "anonymity_mode": "dedicated",
                "intake_complete": 1, "active": 1,
            },
            "people": [{"id": 1, "relationship": "self"}],
            "household": [],
            "identifiers": [],
            "settings": {"paused": "0", "cadence_hours": "168", "anonymity_mode": "dedicated"},
            "counts": {k: 0 for k in rr.ROLLUP_ORDER},
            "listings": [],
            "open_clocks": [],
            "overdue": [],
            "leftovers": [],
            "unhandled_mail": 0,
            "log": [],
            "queue": {"counts": {"needs_you": 0, "waiting": 0, "overdue": 0, "gone": 0}, "groups": {}, "items": []},
            "sample": False,
        }

    def test_null_broker_clock_does_not_attach_to_unknown_vendor_and_unknown_status_safe(self) -> None:
        rep = self._base_report()
        rep["listings"] = [
            {"id": 1, "broker": None, "status": "future_weird_status", "updated_at_utc": "2026-12-01T00:00:00Z"},
        ]
        rep["open_clocks"] = [
            {"id": 10, "broker": None, "kind": "drop_45d", "status": "open", "due_at_utc": "2026-12-01T10:00:00Z"},
        ]
        m = rr.card_model(rep, now=self.NOW)
        self.assertEqual(len(m["vendors"]), 1)
        self.assertEqual(m["vendors"][0]["vendor"], "Unknown vendor")
        self.assertEqual(m["vendors"][0]["status"], "found")
        self.assertIsNone(m["vendors"][0]["next_due"])
        self.assertFalse(m["vendors"][0]["overdue"])

    def test_ledger_digest_reflects_pause_leftovers_unhandled_mail_and_broker_name(self) -> None:
        base = self._base_report()
        base["listings"] = [{"id": 1, "broker": "Spokeo", "status": "filed", "updated_at_utc": "2026-12-01T00:00:00Z"}]
        d0 = rr.ledger_digest(base)

        paused = self._base_report()
        paused["listings"] = list(base["listings"])
        paused["settings"]["paused"] = "on"
        self.assertTrue(rr.is_paused(paused["settings"]))
        self.assertNotEqual(d0, rr.ledger_digest(paused))

        leftover = self._base_report()
        leftover["listings"] = list(base["listings"])
        leftover["leftovers"] = [{"id": 1}]
        self.assertNotEqual(d0, rr.ledger_digest(leftover))

        mail = self._base_report()
        mail["listings"] = list(base["listings"])
        mail["unhandled_mail"] = 2
        self.assertNotEqual(d0, rr.ledger_digest(mail))

        renamed = self._base_report()
        renamed["listings"] = [{"id": 1, "broker": "Whitepages", "status": "filed", "updated_at_utc": "2026-12-01T00:00:00Z"}]
        self.assertNotEqual(d0, rr.ledger_digest(renamed))

    def test_recap_ranks_active_living_ahead_of_inactive_unconfirmed_and_deceased_and_no_dup_prefix(self) -> None:
        rep = self._base_report()
        rep["people"] = [{"id": i} for i in range(1, 6)]
        rep["household"] = [
            {"id": 2, "relationship": "parent", "active": False, "consent_ok": True, "intake_complete": True, "overdue_clocks": 9},
            {"id": 3, "relationship": "other", "active": True, "consent_ok": False, "intake_complete": False, "overdue_clocks": 9},
            {"id": 4, "relationship": "parent", "active": True, "deceased": True, "consent_ok": False, "intake_complete": False},
            {"id": 5, "relationship": "spouse", "active": True, "consent_ok": True, "intake_complete": True, "listings_total": 3, "listings_gone": 1, "needs_you": 1},
        ]
        m = rr.card_model(rep, now=self.NOW)
        recap = rr.render_recap(rep, m, now=self.NOW)
        self.assertIn("WHAT'S NEXT: 0 need you", recap)
        self.assertNotIn("WHAT'S NEXT: What's next:", recap)
        other_lines = [line for line in recap.splitlines() if line.startswith("  #")]
        self.assertTrue(other_lines[0].startswith("  #5 Spouse:"), other_lines)
        self.assertTrue(other_lines[1].startswith("  #3 Household member: unconfirmed consent"), other_lines)
        self.assertTrue(other_lines[2].startswith("  #2 Parent: inactive"), other_lines)

    def test_subsecond_overdue_and_stdcanvas_nfkd_folding(self) -> None:
        self.assertEqual(rr.human_delta("2026-12-01T11:59:59.500000Z", self.NOW), "just overdue")
        self.assertEqual(rr.human_delta("2026-12-01T12:00:00.500000Z", self.NOW), "now")
        self.assertEqual(rr.StdCanvas._san("José Müller"), "JOSE MULLER")


if __name__ == "__main__":
    unittest.main()
