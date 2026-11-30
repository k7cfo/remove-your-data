# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Region codes are compared the same way everywhere: case, whitespace, ASCII only."""
from __future__ import annotations

import sys
from datetime import date

import test_ryd as support

sys.path.insert(0, str(support.REPO / "scripts"))
import ryd_laws  # noqa: E402
import ryd_reply  # noqa: E402

ryd = support.ryd
TODAY = date(2026, 1, 6)


def case_row(**extra: object) -> dict:
    row = {"region": "CA", "attested_region": "CA", "received_on": "2026-01-05",
           "rights": ["delete", "opt_out"], "status": "waiting"}
    row.update(extra)
    return row


class RegionNormalisationTests(support.WorkspaceCase):
    def test_helper(self) -> None:
        self.assertEqual(ryd_laws.normalize_region(" ca\n"), "CA")
        self.assertEqual(ryd_laws.normalize_region(None), "")
        self.assertEqual(ryd_laws.normalize_region("ın"), "ın")
        self.assertEqual(ryd_laws.normalize_region("ſc"), "ſc")

    def test_plan_case_matches_attestation_case_insensitively(self) -> None:
        baseline = ryd_reply.plan_case(case_row(), TODAY)
        self.assertTrue(baseline["public"]["due_verified"])
        for region, attested in (("ca", "CA"), ("Ca ", "CA"), ("CA", " ca"), (" cA ", "Ca")):
            plan = ryd_reply.plan_case(case_row(region=region, attested_region=attested), TODAY)
            self.assertTrue(plan["public"]["due_verified"], (region, attested))
            self.assertEqual(plan["public"]["due_on"], baseline["public"]["due_on"], (region, attested))
        other = ryd_reply.plan_case(case_row(attested_region="NY"), TODAY)
        self.assertFalse(other["public"]["due_verified"])

    def test_appeal_accepts_stored_lowercase_region(self) -> None:
        row = case_row(region="ca ", broker="Example Broker", name="Test Person", sender="self",
                       inbox=None)
        # Not a "not a US state" error: the region is normalised before selection.
        try:
            ryd_reply._render_appeal(row, "test basis", TODAY)
        except ValueError as exc:
            self.assertNotIn("not a US state", str(exc))

    def test_select_pack_strips_and_rejects_non_ascii_lookalikes(self) -> None:
        packs = ryd_laws.load_packs()
        sel = ryd_laws.select_pack(packs, " ca ", on=TODAY, today=TODAY, attested=True)
        self.assertEqual(sel.region, "CA")
        for bad in ("ın", "ſc", "ＣＡ"):
            with self.assertRaises(ryd_laws.LawError, msg=bad):
                ryd_laws.select_pack(packs, bad, on=TODAY, today=TODAY, attested=True)

    def test_record_attestation_normalises_and_rejects(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            ryd.record_attestation(con, pid, " ca ")
            self.assertEqual(ryd.current_attestation(con, pid)["region"], "CA")
            for bad in ("ın", "ſc"):
                with self.assertRaises(ValueError, msg=bad):
                    ryd.record_attestation(con, pid, bad)

    def test_plan_law_request_normalises_region(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            plan = ryd.plan_law_request(con, pid, rights=["delete"], region=" in ", today=TODAY)
            self.assertEqual(plan["region"], "IN")
            with self.assertRaises(ValueError):
                ryd.plan_law_request(con, pid, rights=["delete"], region="ın", today=TODAY)


if __name__ == "__main__":
    import unittest

    unittest.main()
