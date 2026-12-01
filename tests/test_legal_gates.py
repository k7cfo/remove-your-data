# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Legal-clock arithmetic and the gates that stand between a person and a filed request.

Every expected value here is written out by hand (OPM federal holiday list, 5 U.S.C. 6103),
not recomputed with the implementation.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


laws = sys.modules.get("ryd_laws") or _load("ryd_laws")
ryd = sys.modules.get("ryd") or _load("ryd")

PACKS = laws.load_packs()
TODAY = date(2026, 10, 29)

HOLIDAYS = {
    2026: [
        "2026-01-01",  # New Year's Day (Thu)
        "2026-01-19",  # MLK, 3rd Monday of January
        "2026-02-16",  # Washington's Birthday, 3rd Monday of February
        "2026-05-25",  # Memorial Day, last Monday of May
        "2026-06-19",  # Juneteenth (Fri)
        "2026-07-03",  # Independence Day, Saturday July 4 observed on Friday
        "2026-09-07",  # Labor Day, 1st Monday of September
        "2026-10-12",  # Columbus Day, 2nd Monday of October
        "2026-11-11",  # Veterans Day (Wed)
        "2026-11-26",  # Thanksgiving, 4th Thursday of November
        "2026-12-25",  # Christmas (Fri)
    ],
    2027: [
        "2027-01-01",  # New Year's Day (Fri)
        "2027-01-18",  # MLK
        "2027-02-15",  # Washington's Birthday
        "2027-05-31",  # Memorial Day (last Monday, the 31st)
        "2027-06-18",  # Juneteenth, Saturday June 19 observed on Friday
        "2027-07-05",  # Independence Day, Sunday July 4 observed on Monday
        "2027-09-06",  # Labor Day
        "2027-10-11",  # Columbus Day
        "2027-11-11",  # Veterans Day (Thu)
        "2027-11-25",  # Thanksgiving
        "2027-12-24",  # Christmas, Saturday observed on Friday
        "2027-12-31",  # New Year's Day 2028 (Saturday) observed on Friday
    ],
    2021: [
        "2021-01-01", "2021-01-18", "2021-02-15", "2021-05-31", "2021-06-18",
        "2021-07-05", "2021-09-06", "2021-10-11", "2021-11-11", "2021-11-25",
        "2021-12-24",  # Saturday Christmas observed on Friday
        "2021-12-31",  # Saturday January 1, 2022 observed on Friday
    ],
    # 2023 is the year that checks _observed on New Year's Day and Veterans Day:
    # neither falls on a weekend in 2021, 2026 or 2027.
    2023: [
        "2023-01-02",  # New Year's Day, Sunday January 1 observed on Monday
        "2023-01-16",  # MLK
        "2023-02-20",  # Washington's Birthday
        "2023-05-29",  # Memorial Day
        "2023-06-19",  # Juneteenth (Mon)
        "2023-07-04",  # Independence Day (Tue)
        "2023-09-04",  # Labor Day
        "2023-10-09",  # Columbus Day
        "2023-11-10",  # Veterans Day, Saturday November 11 observed on Friday
        "2023-11-23",  # Thanksgiving
        "2023-12-25",  # Christmas (Mon)
    ],
}


class HolidayTableTests(unittest.TestCase):
    def test_federal_holidays_match_opm_list(self) -> None:
        for year, expected in HOLIDAYS.items():
            with self.subTest(year=year):
                self.assertEqual(sorted(d.isoformat() for d in laws.us_federal_holidays(year)), expected)

    def test_sunday_july_fourth_is_observed_monday(self) -> None:
        self.assertEqual(date(2027, 7, 4).weekday(), 6)
        self.assertIn(date(2027, 7, 5), laws.us_federal_holidays(2027))
        self.assertNotIn(date(2027, 7, 4), laws.us_federal_holidays(2027))

    def test_saturday_new_year_is_observed_the_friday_before(self) -> None:
        self.assertEqual(date(2022, 1, 1).weekday(), 5)
        self.assertIn(date(2021, 12, 31), laws.us_federal_holidays(2021))
        self.assertFalse(laws.is_business_day(date(2021, 12, 31)))
        self.assertTrue(laws.is_business_day(date(2021, 12, 30)))

    def test_is_business_day(self) -> None:
        for d, expected in (
            (date(2026, 11, 6), True),     # ordinary Friday
            (date(2026, 11, 7), False),    # Saturday
            (date(2026, 11, 8), False),    # Sunday
            (date(2026, 11, 11), False),   # Veterans Day, Wednesday
            (date(2026, 11, 12), True),
        ):
            with self.subTest(day=d.isoformat()):
                self.assertEqual(laws.is_business_day(d), expected)


class AddDaysTableTests(unittest.TestCase):
    CASES = [
        # (start, days, day_type, expected, why)
        ((2026, 11, 2), 45, "calendar", (2026, 12, 17), "calendar days ignore weekends and holidays"),
        ((2026, 11, 7), 0, "business", (2026, 11, 7), "day 0 is the receipt day itself, even on a Saturday"),
        ((2026, 11, 7), 1, "business", (2026, 11, 9), "Saturday start: day 1 is Monday"),
        ((2026, 11, 8), 1, "business", (2026, 11, 9), "Sunday start: day 1 is Monday"),
        ((2026, 11, 6), 1, "business", (2026, 11, 9), "Friday + 1 skips the weekend"),
        ((2026, 10, 30), 5, "business", (2026, 11, 6), "five business days is one calendar week"),
        ((2026, 11, 6), 5, "business", (2026, 11, 16), "five business days across Veterans Day is a week and a day"),
        ((2026, 11, 9), 2, "business", (2026, 11, 12), "Veterans Day (Wed) is skipped"),
        ((2026, 11, 25), 1, "business", (2026, 11, 27), "Thanksgiving is skipped"),
        ((2026, 12, 24), 1, "business", (2026, 12, 28), "Christmas Friday plus the weekend"),
        ((2026, 7, 2), 1, "business", (2026, 7, 6), "Saturday July 4 observed Friday July 3"),
        ((2027, 7, 2), 1, "business", (2027, 7, 6), "Sunday July 4 observed Monday July 5"),
        ((2021, 12, 30), 1, "business", (2022, 1, 3), "Saturday Jan 1 observed Friday Dec 31"),
        ((2022, 12, 30), 1, "business", (2023, 1, 3), "Sunday Jan 1 observed Monday Jan 2"),
        ((2023, 11, 9), 1, "business", (2023, 11, 13), "Saturday Veterans Day observed Friday Nov 10"),
        ((2026, 1, 16), 1, "business", (2026, 1, 20), "MLK Monday is skipped"),
        ((2026, 5, 22), 1, "business", (2026, 5, 26), "Memorial Day Monday is skipped"),
    ]

    def test_add_days_table(self) -> None:
        for start, days, day_type, expected, why in self.CASES:
            with self.subTest(why=why):
                self.assertEqual(laws.add_days(date(*start), days, day_type), date(*expected))

    def test_unknown_day_type_is_refused(self) -> None:
        with self.assertRaises(laws.LawError):
            laws.add_days(date(2026, 11, 2), 5, "fortnight")


class PackSelectionBoundaryTests(unittest.TestCase):
    def select(self, code: str, **kw):
        args = {"on": TODAY, "today": TODAY, "attested": True}
        args.update(kw)
        return laws.select_pack(PACKS, code, **args)

    def test_effective_date_itself_is_in_effect(self) -> None:
        eff = PACKS["us-co"]["law"]["effective_date"]
        self.assertEqual(eff, "2023-07-01")
        on = self.select("CO", on=date(2023, 7, 1))
        self.assertFalse(on.universal)
        self.assertEqual(on.reason, "state_pack")
        before = self.select("CO", on=date(2023, 6, 30))
        self.assertTrue(before.universal)
        self.assertEqual(before.reason, "not_yet_effective")

    def test_universal_pack_has_no_agent_restrictions(self) -> None:
        universal = PACKS[laws.UNIVERSAL_ID]
        self.assertEqual(laws.agent_check(universal, ["delete", "opt_out", "access"], "agent"), ([], []))

    def test_state_pack_agent_check_is_not_vacuous(self) -> None:
        blocked, _unknown = laws.agent_check(PACKS["us-co"], ["delete", "opt_out"], "agent")
        self.assertEqual(blocked, ["delete"])
        self.assertEqual(laws.agent_check(PACKS["us-co"], ["delete"], "self"), ([], []))

    def test_universal_pack_has_no_clocks(self) -> None:
        universal = PACKS[laws.UNIVERSAL_ID]
        self.assertIsNone(universal["clocks"]["response"])
        for extended in (False, True):
            self.assertEqual(
                laws.compute_clocks(universal, "2026-11-02", ["delete", "opt_out"], extended=extended), []
            )


class LedgerCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-gates-")
        self.workspace = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.workspace)
        self.con = ryd.connect(self.db, readonly=False)

    def tearDown(self) -> None:
        self.con.close()
        self.tmp.cleanup()

    def person(self, region="CO", consent="self", intake=1, active=1, relationship="self",
               country="US") -> int:
        self.con.execute(
            "INSERT INTO person (legal_name, residency_country, residency_region, relationship,"
            " consent_basis, active, intake_complete, created_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("Demo Person", country, region, relationship, consent, active, intake, ryd.utc_iso()),
        )
        return int(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])

    def request(self, pid, **kw):
        args = {"rights": ["delete", "opt_out"], "today": TODAY, "packs": PACKS}
        args.update(kw)
        return ryd.create_law_request(self.con, pid, "Example Data Co", **args)

    def count_requests(self) -> int:
        return int(self.con.execute("SELECT COUNT(*) FROM privacy_request").fetchone()[0])

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ryd, "local_today", return_value=TODAY), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ryd.main(list(argv))
        return code, out.getvalue(), err.getvalue()


class FilingGateTests(LedgerCase):
    def assert_refused(self, pid: int, message: str) -> None:
        with self.assertRaisesRegex(ValueError, message):
            self.request(pid)
        self.assertEqual(self.count_requests(), 0)
        self.con.commit()
        code, out, err = self.run_cli("law-request", "--workspace", str(self.workspace),
                                      "--person-id", str(pid), "--controller", "Example Data Co")
        self.assertEqual(code, 1)
        self.assertIn(message, err)
        self.assertEqual(out, "")
        self.assertEqual(self.count_requests(), 0)

    def test_inactive_person_cannot_file(self) -> None:
        self.assert_refused(self.person(active=0), "inactive")

    def test_unconfirmed_consent_cannot_file(self) -> None:
        self.assert_refused(self.person(consent="unconfirmed", relationship="other"),
                            "consent is unconfirmed; confirm it on the roster first")

    def test_incomplete_intake_cannot_file(self) -> None:
        self.assert_refused(self.person(intake=0), "intake is incomplete")

    def test_complete_active_confirmed_person_can_file(self) -> None:
        out = self.request(self.person())
        self.assertGreater(out["id"], 0)
        self.assertEqual(self.count_requests(), 1)


class AttestationRegionTests(LedgerCase):
    def plan(self, pid, region):
        return ryd.plan_law_request(self.con, pid, rights=["delete", "opt_out"], region=region,
                                    today=TODAY, packs=PACKS)

    def test_attestation_for_another_state_does_not_unlock_a_state_pack(self) -> None:
        pid = self.person(region="CO")
        ryd.record_attestation(self.con, pid, "CO")
        plan = self.plan(pid, "TX")
        self.assertTrue(plan["universal"])
        self.assertEqual(plan["reason"], "no_attestation")
        self.assertIsNone(plan["attestation_id"])
        self.assertEqual(plan["clocks_if_received"], [])
        self.assertTrue(any("Attested region CO differs from TX" in w for w in plan["warnings"]))

    def test_matching_attestation_unlocks_the_state_pack(self) -> None:
        pid = self.person(region="CO")
        aid = ryd.record_attestation(self.con, pid, "CO")
        plan = self.plan(pid, "CO")
        self.assertFalse(plan["universal"])
        self.assertEqual(plan["reason"], "state_pack")
        self.assertEqual(plan["attestation_id"], aid)

    def test_non_us_residency_is_refused(self) -> None:
        pid = self.person(region="", country="GB")
        with self.assertRaisesRegex(ValueError, "not recorded as US-resident"):
            self.plan(pid, "")
        self.con.commit()
        code, _out, err = self.run_cli("law-plan", "--workspace", str(self.workspace),
                                       "--person-id", str(pid))
        self.assertEqual(code, 1)
        self.assertIn("not recorded as US-resident", err)

    def test_california_plan_carries_drop_hint(self) -> None:
        pid = self.person(region="CA")
        ryd.record_attestation(self.con, pid, "CA")
        plan = self.plan(pid, "CA")
        self.assertFalse(plan["universal"])
        hints = [w for w in plan["warnings"] if "CA DROP first" in w]
        self.assertEqual(len(hints), 1)
        self.con.commit()
        code, out, _err = self.run_cli("law-plan", "--workspace", str(self.workspace),
                                       "--person-id", str(pid))
        self.assertEqual(code, 0)
        self.assertIn("! California resident: file CA DROP first", out)
        code, out, _err = self.run_cli("law-plan", "--workspace", str(self.workspace),
                                       "--person-id", str(pid), "--json")
        self.assertTrue(any("CA DROP first" in w for w in json.loads(out)["warnings"]))

    def test_other_states_carry_no_drop_hint(self) -> None:
        pid = self.person(region="CO")
        ryd.record_attestation(self.con, pid, "CO")
        self.assertFalse(any("DROP" in w for w in self.plan(pid, "CO")["warnings"]))


if __name__ == "__main__":
    unittest.main()
