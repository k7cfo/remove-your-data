# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""US state law packs: validation, selection, clocks, rendering and ledger rules."""

from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import sqlite3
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


laws = _load("ryd_laws")
ryd = sys.modules.get("ryd") or _load("ryd")

PACKS = laws.load_packs()
RECEIVED = date(2026, 11, 2)  # a Monday
TODAY = date(2026, 10, 29)

# code: (response, extension, appeal response, appeal extension, deletion scope,
#        agent for opt_out, agent for delete)
EXPECTED = {
    "CA": (45, 45, None, None, "collected_from_consumer", True, True),
    "CO": (45, 45, 45, 60, "all_personal_data", True, False),
    "CT": (45, 45, 60, None, "all_personal_data", True, False),
    "DE": (45, 45, 60, None, "all_personal_data", True, False),
    "FL": (45, 15, 60, None, "all_personal_data", False, False),
    "IN": (45, 45, 60, None, "all_personal_data", False, False),
    "IA": (90, 45, 60, None, "provided_by_consumer", False, False),
    "KY": (45, 45, 60, None, "all_personal_data", False, False),
    "MD": (45, 45, 60, None, "all_personal_data", True, False),
    "MN": (45, 45, 45, 60, "all_personal_data", True, False),
    "MT": (45, 45, 60, None, "all_personal_data", True, False),
    "NE": (45, 45, 60, None, "all_personal_data", True, False),
    "NH": (45, 45, 60, None, "all_personal_data", True, False),
    "NJ": (45, 45, 45, None, "all_personal_data", True, False),
    "OR": (45, 45, 45, None, "all_personal_data", True, False),
    "RI": (45, 45, 60, None, "all_personal_data", True, False),
    "TN": (45, 45, 60, None, "all_personal_data", False, False),
    "TX": (45, 45, 60, None, "all_personal_data", True, False),
    "UT": (45, 45, None, None, "provided_by_consumer", None, None),
    "VA": (45, 45, 60, None, "all_personal_data", False, False),
}
EFFECTIVE = {
    "CA": "2020-01-01", "CO": "2023-07-01", "CT": "2023-07-01", "DE": "2025-01-01",
    "FL": "2024-07-01", "IN": "2026-01-01", "IA": "2025-01-01", "KY": "2026-01-01",
    "MD": "2025-10-01", "MN": "2025-07-31", "MT": "2024-10-01", "NE": "2025-01-01",
    "NH": "2025-01-01", "NJ": "2025-01-15", "OR": "2024-07-01", "RI": "2026-01-01",
    "TN": "2025-07-01", "TX": "2024-07-01", "UT": "2023-12-31", "VA": "2023-01-01",
}


def pack(code: str) -> dict:
    return PACKS[f"us-{code.lower()}"]


def select(code: str, **kw):
    args = {"on": TODAY, "today": TODAY, "attested": True}
    args.update(kw)
    return laws.select_pack(PACKS, code, **args)


class PackDataTests(unittest.TestCase):
    def test_every_pack_validates(self) -> None:
        results = laws.validate_dir()
        self.assertEqual({k: v for k, v in results.items() if v}, {})
        self.assertEqual(len(results), 21)

    def test_schema_documents_the_validator_keys(self) -> None:
        schema = json.loads((REPO / "laws" / "schema.json").read_text(encoding="utf-8"))
        self.assertEqual(tuple(schema["required"]), laws.TOP_KEYS)

    def test_regions_cover_fifty_states_and_dc(self) -> None:
        self.assertEqual(len(laws.US_REGIONS), 51)
        self.assertIn("DC", laws.US_REGIONS)

    def test_matrix_of_twenty_states(self) -> None:
        states = sorted(p["jurisdiction"]["region"] for p in PACKS.values() if p["pack_id"] != "us-universal")
        self.assertEqual(states, sorted(EXPECTED))

    def test_effective_dates(self) -> None:
        for code, eff in EFFECTIVE.items():
            with self.subTest(code=code):
                self.assertEqual(pack(code)["law"]["effective_date"], eff)

    def test_sources_hashed_and_checked(self) -> None:
        for p in PACKS.values():
            for s in p["sources"]:
                with self.subTest(pack=p["pack_id"], source=s["id"]):
                    # A source re-read on a later date is fine; it must not predate the first check.
                    self.assertGreaterEqual(s["checked_on"], "2026-10-29")
                    self.assertLessEqual(s["checked_on"], p["verified_on"])
                    self.assertRegex(s["sha256"], r"^[0-9a-f]{64}$")
                    self.assertTrue(s["url"].startswith("https://"))

    def test_iowa_has_no_correction_right_and_cites_715d_3(self) -> None:
        ia = pack("IA")
        self.assertFalse(ia["rights"]["correct"]["available"])
        for clock in (ia["clocks"]["response"], ia["clocks"]["extension"], ia["clocks"]["appeal"]["response"]):
            self.assertTrue(clock["cite"].startswith("715D.3"), clock["cite"])

    def test_utah_correction_right_is_backed_by_the_current_section(self) -> None:
        ut = pack("UT")
        self.assertTrue(ut["rights"]["correct"]["available"])
        backing = [s for s in ut["sources"] if "correct" in s["supports"]]
        self.assertTrue(backing)
        self.assertIn("2026070120250507", backing[0]["url"])

    def test_no_numeric_appeal_filing_window(self) -> None:
        for p in PACKS.values():
            ap = p["clocks"]["appeal"]
            with self.subTest(pack=p["pack_id"]):
                self.assertNotIsInstance(ap.get("consumer_filing_window"), int)
                if ap["available"]:
                    self.assertIn("reasonable", ap["consumer_filing_window"])


class ClockTests(unittest.TestCase):
    def test_response_extension_and_appeal_per_state(self) -> None:
        for code, (resp, ext, appeal, appeal_ext, _scope, _a, _d) in EXPECTED.items():
            p = pack(code)
            with self.subTest(code=code):
                clocks = {c["name"]: c for c in laws.compute_clocks(p, RECEIVED, ["delete"])}
                self.assertEqual(clocks["response"]["due"], date.fromordinal(RECEIVED.toordinal() + resp).isoformat())
                ext_rows = {c["name"]: c for c in laws.compute_clocks(p, RECEIVED, ["delete"], extended=True)}
                self.assertEqual(ext_rows["extended_response"]["due"],
                                 date.fromordinal(RECEIVED.toordinal() + resp + ext).isoformat())
                self.assertEqual(p["clocks"]["extension"]["days"], ext)
                if appeal is None:
                    with self.assertRaises(laws.LawError):
                        laws.appeal_clock(p, RECEIVED)
                else:
                    self.assertEqual(laws.appeal_clock(p, RECEIVED)["due"],
                                     date.fromordinal(RECEIVED.toordinal() + appeal).isoformat())
                if appeal_ext is None:
                    if appeal is not None:
                        with self.assertRaises(laws.LawError):
                            laws.appeal_clock(p, RECEIVED, extended=True)
                else:
                    self.assertEqual(laws.appeal_clock(p, RECEIVED, extended=True)["due"],
                                     date.fromordinal(RECEIVED.toordinal() + appeal + appeal_ext).isoformat())

    def test_extension_notice_must_fall_in_initial_period(self) -> None:
        for code, (resp, *_rest) in EXPECTED.items():
            p = pack(code)
            last = date.fromordinal(RECEIVED.toordinal() + resp)
            with self.subTest(code=code):
                self.assertTrue(laws.extension_allowed(p, RECEIVED, last))
                self.assertFalse(laws.extension_allowed(p, RECEIVED, date.fromordinal(last.toordinal() + 1)))

    def test_california_business_day_clocks(self) -> None:
        p = pack("CA")
        start = date(2026, 11, 20)  # Friday before Thanksgiving week
        rows = {c["name"]: c for c in laws.compute_clocks(p, start, ["delete", "opt_out"])}
        self.assertEqual(rows["acknowledgement"]["due"], "2026-12-07")
        self.assertEqual(rows["acknowledgement"]["day_type"], "business")
        self.assertEqual(rows["opt_out"]["due"], "2026-12-14")
        self.assertEqual(rows["response"]["due"], "2027-01-04")
        only_opt = {c["name"] for c in laws.compute_clocks(p, start, ["opt_out"])}
        self.assertEqual(only_opt, {"opt_out"})

    def test_other_states_count_opt_out_in_the_response_clock(self) -> None:
        rows = laws.compute_clocks(pack("CO"), RECEIVED, ["opt_out"])
        self.assertEqual([r["name"] for r in rows], ["response"])

    def test_federal_holidays_observed(self) -> None:
        h2027 = laws.us_federal_holidays(2027)
        self.assertIn(date(2027, 6, 18), h2027)    # Juneteenth on Saturday
        self.assertIn(date(2027, 12, 24), h2027)   # Christmas on Saturday
        self.assertIn(date(2027, 12, 31), h2027)   # 2028-01-01 is a Saturday
        self.assertIn(date(2026, 11, 26), laws.us_federal_holidays(2026))
        self.assertFalse(laws.is_business_day(date(2026, 11, 28)))
        self.assertEqual(laws.add_days(date(2026, 12, 31), 1, "business"), date(2027, 1, 4))
        with self.assertRaises(laws.LawError):
            laws.add_days(RECEIVED, 1, "fortnight")


class SelectionTests(unittest.TestCase):
    def test_state_pack_when_attested_and_in_effect(self) -> None:
        sel = select("CO")
        self.assertFalse(sel.universal)
        self.assertEqual(sel.reason, "state_pack")
        self.assertEqual(sel.pack_ref, "us-co@2026.10.29")

    def test_fallbacks(self) -> None:
        cases = {
            "no_pack": select("NY"),
            "no_attestation": select("CO", attested=False),
            "not_yet_effective": select("KY", on=date(2025, 12, 31)),
            "stale": select("CO", today=date(2027, 4, 30)),
            "narrow_law": select("FL"),
            "requested_universal": select("CO", force_universal=True),
        }
        for reason, sel in cases.items():
            with self.subTest(reason=reason):
                self.assertTrue(sel.universal)
                self.assertEqual(sel.reason, reason)
                self.assertEqual(sel.pack["pack_id"], "us-universal")

    def test_review_date_itself_is_not_stale(self) -> None:
        self.assertFalse(select("CO", today=date(2027, 4, 29)).universal)

    def test_superseded_follows_replacement_or_falls_back(self) -> None:
        packs = copy.deepcopy(PACKS)
        old = packs["us-co"]
        old["status"] = "superseded"
        old["superseded_by"] = "us-co-2027"
        sel = laws.select_pack(packs, "CO", on=TODAY, today=TODAY, attested=True)
        self.assertTrue(sel.universal)
        self.assertEqual(sel.reason, "superseded")
        new = copy.deepcopy(PACKS["us-co"])
        new["pack_id"] = "us-co-2027"
        new["pack_version"] = "2026.11.01"
        new["supersedes"] = "us-co@2026.10.29"
        new["changelog"].append({"version": "2026.11.01", "date": "2026-11-01", "change": "test"})
        self.assertEqual(laws.validate_pack(new, "us-co-2027.json"), [])
        packs["us-co-2027"] = new
        sel = laws.select_pack(packs, "CO", on=TODAY, today=TODAY, attested=True)
        self.assertFalse(sel.universal)
        self.assertEqual(sel.pack_ref, "us-co-2027@2026.11.01")

    def test_unverified_or_invalid_pack_falls_back(self) -> None:
        packs = copy.deepcopy(PACKS)
        packs["us-tx"]["status"] = "unverified"
        self.assertEqual(laws.select_pack(packs, "TX", on=TODAY, today=TODAY, attested=True).reason, "unverified")
        packs["us-tx"]["status"] = "current"
        packs["us-tx"]["clocks"]["response"]["day_type"] = "weeks"
        self.assertEqual(laws.select_pack(packs, "TX", on=TODAY, today=TODAY, attested=True).reason, "invalid_pack")

    def test_florida_needs_coverage_assertion(self) -> None:
        sel = select("FL", controller_covered=True)
        self.assertFalse(sel.universal)
        self.assertEqual(sel.pack["clocks"]["extension"]["days"], 15)

    def test_california_routes_to_drop_first(self) -> None:
        sel = select("CA")
        self.assertTrue(any("DROP" in w for w in sel.warnings))

    def test_non_us_region_rejected(self) -> None:
        with self.assertRaises(laws.LawError):
            select("ON")


class RenderTests(unittest.TestCase):
    def render(self, code: str, rights=("delete", "opt_out"), sender="self", **kw):
        return laws.render_request(select(code, **kw), controller="Example Data Co",
                                   name="Demo Person", rights=list(rights), sender=sender)[1]

    def test_universal_makes_no_statutory_claim(self) -> None:
        for region in laws.US_REGIONS:
            sel = laws.select_pack(PACKS, region, on=TODAY, today=TODAY, attested=False)
            with self.subTest(region=region):
                self.assertTrue(sel.universal)
                text = laws.render_request(sel, controller="Example Data Co", name="Demo Person",
                                           rights=["delete", "opt_out"], sender="self")[1]
                self.assertIn("voluntary request", text)
                self.assertNotRegex(text, r"\d+ (business )?days")
                self.assertNotIn("subject to", text)
                self.assertNotIn("$", text)

    def test_state_wording_is_conditional(self) -> None:
        for code in EXPECTED:
            kw = {"controller_covered": True} if code == "FL" else {}
            with self.subTest(code=code):
                text = self.render(code, **kw)
                self.assertIn("To the extent your organization is subject to", text)
                self.assertIn(pack(code)["law"]["name"], text)
                self.assertNotIn("$", text)
                self.assertNotIn("\n\n\n", text)

    def test_appeal_sentence_only_where_an_appeal_exists(self) -> None:
        self.assertNotIn("how to appeal", self.render("UT"))
        self.assertNotIn("how to appeal", self.render("CA"))
        self.assertIn("how to appeal", self.render("CO"))

    def test_narrow_deletion_scope_adds_voluntary_ask(self) -> None:
        for code in ("IA", "UT"):
            with self.subTest(code=code):
                self.assertIn("may cover only personal data I provided to you", self.render(code))
        self.assertIn("you collected from me", self.render("CA"))
        self.assertNotIn("may cover only", self.render("CO"))
        self.assertNotIn("may cover only", self.render("IA", rights=("opt_out",)))
        self.assertIn("minimal record", self.render("OR"))

    def test_california_text_names_business_day_clocks(self) -> None:
        text = self.render("CA")
        self.assertIn("10 business days", text)
        self.assertIn("15 business days", text)

    def test_authorized_agent_rules(self) -> None:
        for code, (*_r, agent_opt, agent_delete) in EXPECTED.items():
            kw = {"controller_covered": True} if code == "FL" else {}
            with self.subTest(code=code):
                if agent_delete is False:
                    with self.assertRaises(laws.LawError):
                        self.render(code, rights=("delete",), sender="agent", **kw)
                else:
                    self.assertIn("authorized agent", self.render(code, rights=("delete",), sender="agent", **kw))
                if agent_opt is False:
                    with self.assertRaises(laws.LawError):
                        self.render(code, rights=("opt_out",), sender="agent", **kw)
                else:
                    self.render(code, rights=("opt_out",), sender="agent", **kw)
        blocked, unknown = laws.agent_check(pack("UT"), ["delete"], "agent")
        self.assertEqual((blocked, unknown), ([], ["delete"]))
        self.assertEqual(laws.agent_check(pack("CO"), ["delete"], "self"), ([], []))

    def test_appeal_letter(self) -> None:
        _tid, text = laws.render_appeal(pack("MN"), "MN", controller="Example Data Co", name="Demo Person",
                                        received_on="2026-11-02", sender="self")
        self.assertIn("within 45 days", text)
        self.assertIn("60 more days", text)
        with self.assertRaises(laws.LawError):
            laws.render_appeal(pack("UT"), "UT", controller="X", name="Y", received_on="2026-11-02", sender="self")

    def test_parse_rights(self) -> None:
        self.assertEqual(laws.parse_rights(None), ["delete", "opt_out"])
        self.assertEqual(laws.parse_rights("opt-out, delete,delete"), ["opt_out", "delete"])
        with self.assertRaises(laws.LawError):
            laws.parse_rights("erase")


class ValidatorTests(unittest.TestCase):
    def errors(self, mutate) -> list[str]:
        p = copy.deepcopy(pack("CO"))
        mutate(p)
        return laws.validate_pack(p, "us-co.json")

    def test_rejects_bad_packs(self) -> None:
        def numeric_window(p): p["clocks"]["appeal"]["consumer_filing_window"] = 30
        def bad_hash(p): p["sources"][0]["sha256"] = "abc"
        def unknown_source(p): p["clocks"]["response"]["source"] = "nope"
        def day_type(p): p["clocks"]["extension"]["day_type"] = "weeks"
        def no_changelog(p): p["changelog"] = [{"version": "2000.01.01", "date": "2000-01-01", "change": "x"}]
        def http(p): p["sources"][0]["url"] = "http://example.com"
        def agent(p): p["rights"]["delete"]["authorized_agent"] = "yes"
        def review(p): p["review_by"] = p["verified_on"]
        def extra(p): p["surprise"] = 1
        def superseded(p): p["status"] = "superseded"
        for fn in (numeric_window, bad_hash, unknown_source, day_type, no_changelog, http, agent,
                   review, extra, superseded):
            with self.subTest(fn=fn.__name__):
                self.assertTrue(self.errors(fn))
        self.assertTrue(laws.validate_pack(pack("CO"), "us-tx.json"))

    def test_universal_cannot_carry_clocks(self) -> None:
        p = copy.deepcopy(PACKS["us-universal"])
        p["clocks"]["response"] = copy.deepcopy(pack("CO")["clocks"]["response"])
        self.assertTrue(laws.validate_pack(p, "us-universal.json"))

    def test_validate_dir_flags_missing_universal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "us-co.json").write_text(json.dumps(pack("CO")), encoding="utf-8")
            res = laws.validate_dir(Path(tmp))
            self.assertIn("(set)", res)


class ValidatorStrictnessTests(unittest.TestCase):
    """The validator enforces what laws/schema.json documents, on real dates and real templates."""

    def mutated(self, mutate, base: str = "CO") -> list[str]:
        p = copy.deepcopy(pack(base))
        mutate(p)
        return laws.validate_pack(p, f"us-{base.lower()}.json")

    def test_impossible_and_odd_dates_are_rejected(self) -> None:
        def review(p): p["review_by"] = "2027-02-31"
        def effective(p): p["law"]["effective_date"] = "2024-99-99"
        def verified(p): p["verified_on"] = "2026-13-45"
        def checked(p): p["sources"][0]["checked_on"] = "2026-99-99"
        def changelog(p): p["changelog"][0]["date"] = "2026-02-30"
        def unicode_digits(p): p["verified_on"] = "２０２６-10-29"
        def newline(p): p["review_by"] = p["review_by"] + "\n"
        def sha_newline(p): p["sources"][0]["sha256"] += "\n"
        def version_newline(p):
            p["pack_version"] += "\n"
            p["changelog"][-1]["version"] = p["pack_version"]
        for fn in (review, effective, verified, checked, changelog, unicode_digits, newline,
                   sha_newline, version_newline):
            with self.subTest(fn=fn.__name__):
                self.assertTrue(self.mutated(fn))

    def test_date_order_is_checked_as_dates(self) -> None:
        def source_after_verified(p): p["sources"][0]["checked_on"] = "2026-10-30"
        def review_before(p): p["review_by"] = "2026-10-28"
        for fn in (source_after_verified, review_before):
            with self.subTest(fn=fn.__name__):
                self.assertTrue(self.mutated(fn))

    def test_parse_date_raises_law_error_only(self) -> None:
        for bad in ("2026-11-30\n", "２０２６-11-30", "2027-02-31", "2026-13-01", "", None, 20261130):
            with self.subTest(bad=bad):
                with self.assertRaises(laws.LawError):
                    laws.parse_date(bad)
        self.assertEqual(laws.parse_date("2026-11-30"), date(2026, 11, 30))

    def test_holes_the_schema_closes(self) -> None:
        def no_supports(p): del p["sources"][0]["supports"]
        def no_role(p): del p["reviewer"]["role"]
        def no_cl_date(p): del p["changelog"][0]["date"]
        def no_cl_change(p): del p["changelog"][0]["change"]
        def no_jur_name(p): del p["jurisdiction"]["name"]
        def passport(p): p["applicability"]["attestations_required"] = ["passport"]
        def blank_version(p): p["law"]["law_version"] = " "
        def bare_scheme(p): p["sources"][0]["url"] = "https://"
        def extra_law(p): p["law"]["surprise"] = 1
        def extra_source(p): p["sources"][0]["surprise"] = 1
        def legal_review_str(p): p["reviewer"]["legal_review"] = "no"
        for fn in (no_supports, no_role, no_cl_date, no_cl_change, no_jur_name, passport,
                   blank_version, bare_scheme, extra_law, extra_source, legal_review_str):
            with self.subTest(fn=fn.__name__):
                self.assertTrue(self.mutated(fn))

    def test_schema_required_and_enums_hold_for_every_pack(self) -> None:
        schema = json.loads((REPO / "laws" / "schema.json").read_text(encoding="utf-8"))
        props = schema["properties"]
        for pid, p in PACKS.items():
            with self.subTest(pack=pid):
                for key in props["jurisdiction"]["required"]:
                    self.assertIn(key, p["jurisdiction"])
                for key in props["reviewer"]["required"]:
                    self.assertIn(key, p["reviewer"])
                for e in p["changelog"]:
                    for key in props["changelog"]["items"]["required"]:
                        self.assertIn(key, e)
                for s in p["sources"]:
                    for key in props["sources"]["items"]["required"]:
                        self.assertIn(key, s)
                    self.assertEqual(set(s), set(props["sources"]["items"]["properties"]))
                if p["law"]:
                    for key in props["law"]["required"]:
                        self.assertIn(key, p["law"])
                for a in p["applicability"]["attestations_required"]:
                    self.assertIn(a, props["applicability"]["properties"]["attestations_required"]["items"]["enum"])
        # every enum the validator hard-codes matches the schema
        self.assertEqual(
            tuple(props["applicability"]["properties"]["attestations_required"]["items"]["enum"]),
            laws.ATTESTATIONS)
        self.assertEqual(tuple(props["status"]["enum"]), laws.STATUSES)
        self.assertEqual(tuple(props["deletion_scope"]["properties"]["value"]["enum"]), laws.SCOPES)

    def test_template_placeholders_must_be_supplied_by_the_renderer(self) -> None:
        def request_in_universal_slot(p): p["templates"]["request"] = "us-universal-request-v1"
        def appeal_is_request(p): p["templates"]["appeal"] = "us-universal-request-v1"
        self.assertEqual(self.mutated(request_in_universal_slot), [])  # subset of the state keys is fine
        self.assertTrue(self.mutated(appeal_is_request))
        univ = copy.deepcopy(PACKS["us-universal"])
        univ["templates"]["request"] = "us-state-request-v1"
        errs = laws.validate_pack(univ, "us-universal.json")
        self.assertTrue(any("rights_label" in e for e in errs), errs)
        # a template with an unknown placeholder, in a scratch directory
        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp)
            for f in (REPO / "laws" / "templates").glob("*.txt"):
                (tdir / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
            (tdir / "us-state-request-v1.txt").write_text("Hi $controller $nope ${also_nope} $", encoding="utf-8")
            errs = laws.validate_pack(copy.deepcopy(pack("CO")), "us-co.json", tdir)
            self.assertTrue(any("nope" in e and "also_nope" in e for e in errs), errs)
            self.assertTrue(any("invalid placeholders" in e for e in errs), errs)

    def test_every_shipped_template_renders(self) -> None:
        for code in EXPECTED:
            with self.subTest(code=code):
                kw = {"controller_covered": True} if code == "FL" else {}
                sel = select(code, **kw)
                laws.render_request(sel, controller="X", name="Y", rights=["delete"], sender="self")
                if sel.pack["clocks"]["appeal"]["available"]:
                    laws.render_appeal(sel.pack, code, controller="X", name="Y",
                                       received_on="2026-11-02", sender="self")

    def test_effective_date_source_should_support_effective_date(self) -> None:
        def unsupported(p): p["sources"][0]["supports"] = ["response"]
        p = copy.deepcopy(pack("CO"))
        self.assertEqual(laws.pack_warnings(p), [])
        unsupported(p)
        self.assertTrue(laws.pack_warnings(p))
        flagged = {pid for pid, q in PACKS.items() if laws.pack_warnings(q)}
        self.assertLessEqual(flagged, {"us-ct"})  # us-ct: needs source check, data not edited here

    def test_juneteenth_is_a_holiday_from_2021_only(self) -> None:
        self.assertTrue(laws.is_business_day(date(2020, 6, 19)))
        self.assertNotIn(date(2020, 6, 19), laws.us_federal_holidays(2020))
        self.assertFalse(laws.is_business_day(date(2021, 6, 18)))  # observed (19th is a Saturday)
        self.assertFalse(laws.is_business_day(date(2022, 6, 20)))  # observed (19th is a Sunday)
        self.assertFalse(laws.is_business_day(date(2026, 6, 19)))

    def test_region_input_is_stripped_and_territories_named(self) -> None:
        sel = select(" ca ")
        self.assertEqual(sel.region, "CA")
        for code in ("PR", "GU", "VI", "AS", "MP"):
            with self.subTest(code=code):
                with self.assertRaises(laws.LawError) as cm:
                    select(code)
                self.assertIn("territor", str(cm.exception))
                self.assertNotIn("non-US", str(cm.exception))
        with self.assertRaises(laws.LawError) as cm:
            select("ZZ")
        self.assertIn("non-US", str(cm.exception))
class PackHonoredTests(unittest.TestCase):
    """Rendering and clocks follow what the pack declares (rights, extension rules, voice)."""

    def packs_with(self, code: str, mutate) -> dict:
        packs = dict(PACKS)
        p = copy.deepcopy(pack(code))
        mutate(p)
        packs[f"us-{code.lower()}"] = p
        return packs

    def test_unavailable_right_is_refused_for_a_state_request(self) -> None:
        packs = self.packs_with("UT", lambda p: p["rights"]["correct"].update(available=False))
        sel = laws.select_pack(packs, "UT", on=TODAY, today=TODAY, attested=True)
        with self.assertRaises(laws.LawError) as cm:
            laws.render_request(sel, controller="X", name="Y", rights=["correct"], sender="self")
        self.assertIn("--universal", str(cm.exception))
        self.assertIn("correct", str(cm.exception))
        laws.render_request(sel, controller="X", name="Y", rights=["delete"], sender="self")
        # voluntary wording makes no statutory claim, so it is still allowed
        uni = laws.select_pack(packs, "UT", on=TODAY, today=TODAY, attested=True, force_universal=True)
        laws.render_request(uni, controller="X", name="Y", rights=["correct"], sender="self")

    def test_shipped_unavailable_rights_are_refused(self) -> None:
        # No shipped pack marks a right unavailable today, so a loop over shipped flags alone never
        # runs. Every state pack also gets a mutated copy with "delete" marked unavailable.
        cases = []
        for pid, p in PACKS.items():
            if pid == "us-universal":
                continue
            code = p["jurisdiction"]["region"]
            for right, r in p["rights"].items():
                if not r["available"]:
                    cases.append((pid, right, PACKS))
            mutated = dict(PACKS)
            mutated[pid] = copy.deepcopy(p)
            mutated[pid]["rights"]["delete"]["available"] = False
            cases.append((pid, "delete", mutated))
        self.assertGreaterEqual(len(cases), len(PACKS) - 1)
        for pid, right, packs in cases:
            code = packs[pid]["jurisdiction"]["region"]
            with self.subTest(pack=pid, right=right):
                sel = laws.select_pack(packs, code, on=TODAY, today=TODAY, attested=True,
                                       controller_covered=True)
                self.assertFalse(sel.universal, sel.reason)
                with self.assertRaises(laws.LawError) as cm:
                    laws.render_request(sel, controller="X", name="Y", rights=[right], sender="self")
                self.assertIn(right, str(cm.exception))
                uni = laws.select_pack(packs, code, on=TODAY, today=TODAY, attested=True,
                                       controller_covered=True, force_universal=True)
                self.assertIn("voluntary request", laws.render_request(
                    uni, controller="X", name="Y", rights=[right], sender="self")[1])

    # In a letter an agent or parent sends, these would point the request at the SENDER.
    SENDER_SELF_REFS = ("about me", "from me", "Opt me", "give me", "Give me", "my personal",
                        "my data", "I provided", "tells me", "locate my")

    def assert_about_the_consumer(self, text: str) -> None:
        body = text.split("\nName:")[0]
        for phrase in self.SENDER_SELF_REFS:
            self.assertNotIn(phrase, body)

    def test_agent_and_parent_state_letters_speak_about_the_consumer(self) -> None:
        for code in EXPECTED:
            p = pack(code)
            for sender in ("agent", "parent"):
                blocked, _unknown = laws.agent_check(p, list(laws.RIGHTS), sender)
                rights = [r for r in laws.RIGHTS if r not in blocked and p["rights"][r]["available"]]
                if not rights:
                    continue
                with self.subTest(code=code, sender=sender, rights=rights):
                    text = laws.render_request(select(code, controller_covered=True), controller="X",
                                               name="Y", rights=rights, sender=sender)[1]
                    self.assert_about_the_consumer(text)
                    self.assertIn("if it tells the consumer within the first", text)
                    if "delete" in rights:
                        self.assertIn("- Delete the personal data you hold about the consumer named below.", text)
                    if "opt_out" in rights:
                        self.assertIn("- Opt the consumer named below out of the sale of the consumer's "
                                      "personal data", text)
        parent_ca = laws.render_request(select("CA"), controller="X", name="Y", rights=["delete"],
                                        sender="parent")[1]
        self.assertIn("only personal data you collected from the consumer.", parent_ca)
        self.assertIn("delete personal data about the consumer that you obtained from other sources", parent_ca)
        parent_ia = laws.render_request(select("IA", controller_covered=True), controller="X", name="Y",
                                        rights=["delete"], sender="parent")[1]
        self.assertIn("only personal data the consumer provided to you.", parent_ia)
        parent_or = laws.render_request(select("OR"), controller="X", name="Y", rights=["delete"],
                                        sender="parent")[1]
        self.assertIn("If you obtained the consumer's data from another source", parent_or)
        self.assert_about_the_consumer(parent_or)

    def test_self_and_household_state_letters_stay_first_person(self) -> None:
        for sender in ("self", "household"):
            with self.subTest(sender=sender):
                text = laws.render_request(select("CA"), controller="X", name="Y",
                                           rights=["delete", "opt_out", "access"], sender=sender)[1]
                self.assertIn("- Delete the personal data you hold about me.", text)
                self.assertIn("- Opt me out of the sale of my personal data", text)
                self.assertIn("you collected from me", text)
                self.assertIn("if it tells me within the first 45 days", text)
                self.assertNotIn("the consumer named below", text)

    def test_appeal_timing_speaks_about_the_consumer_for_agent_and_parent(self) -> None:
        for code, row in EXPECTED.items():
            if row[2] is None:
                continue
            for sender in ("agent", "parent", "self", "household"):
                with self.subTest(code=code, sender=sender):
                    text = laws.render_appeal(pack(code), code, controller="X", name="Y",
                                              received_on="2026-11-02", sender=sender)[1]
                    self.assertNotIn("$", text)
                    if sender in ("agent", "parent"):
                        self.assert_about_the_consumer(text)
                        self.assertIn("a controller tells the consumer in writing", text)
                    else:
                        self.assertIn("a controller tells me in writing", text)

    def test_universal_letter_on_behalf_names_the_person_not_the_sender(self) -> None:
        for sender in ("agent", "parent"):
            with self.subTest(sender=sender):
                text = laws.render_request(select("CO", force_universal=True), controller="X", name="Y",
                                           rights=["delete", "opt_out"], sender=sender)[1]
                self.assert_about_the_consumer(text)
                self.assertNotIn("delete my personal information", text)
                self.assertIn("you hold about the person named below", text)
                self.assertIn("- Delete the personal data you hold about the person named below.", text)
                self.assertIn("voluntary request", text)
                self.assertNotIn("$", text)
        for sender in ("self", "household"):
            with self.subTest(sender=sender):
                text = laws.render_request(select("CO", force_universal=True), controller="X", name="Y",
                                           rights=["delete"], sender=sender)[1]
                self.assertIn("you hold about me", text)
                self.assertIn("- Delete the personal data you hold about me.", text)

    def test_cli_agent_and_guardian_letters_ask_about_the_consumer(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-voice-") as tmp:
            ws = str(Path(tmp) / "ws")

            def run(*argv):
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = ryd.main(list(argv))
                return code, out.getvalue(), err.getvalue()

            self.assertEqual(run("init", "--workspace", ws)[0], 0)
            people = (("Alex Client", "other", "authorized_agent", "CA", "authorized-agent"),
                      ("Kid Example", "child", "parent_of_minor", "CO", "guardian"))
            for pid, (name, rel, consent, region, mode) in enumerate(people, start=1):
                self.assertEqual(run("add-person", "--workspace", ws, "--name", name, "--relationship", rel,
                                     "--consent", consent)[0], 0)
                self.assertEqual(run("add-ident", "--workspace", ws, "--person-id", str(pid), "--kind", "email",
                                     "--value", f"person{pid}@example.com")[0], 0)
                self.assertEqual(run("attest-residency", "--workspace", ws, "--person-id", str(pid),
                                     "--region", region, "--confirm", "--on", "2026-10-29")[0], 0)
                self.assertEqual(run("record-filer", "--workspace", ws, "--person-id", str(pid),
                                     "--mode", mode)[0], 0)
            code, agent, err = run("law-request", "--workspace", ws, "--person-id", "1", "--controller",
                                   "Acme Data", "--on", "2026-10-29",
                                   "--rights", "delete,opt_out,access,correct,portability")
            self.assertEqual(code, 0, err)
            self.assertIn("The consumer is a resident of California.", agent)
            self.assertIn("- Delete the personal data you hold about the consumer named below.", agent)
            self.assertIn("you collected from the consumer.", agent)
            self.assertIn("authorized agent", agent)
            self.assert_about_the_consumer(agent)
            code, guardian, err = run("law-request", "--workspace", ws, "--person-id", "2", "--controller",
                                      "Acme Data", "--on", "2026-10-29", "--rights", "delete,opt_out,access")
            self.assertEqual(code, 0, err)
            self.assertIn("parent or legal guardian", guardian)
            self.assertIn("The consumer is a resident of Colorado.", guardian)
            self.assertIn("- Confirm whether you process the personal data of the consumer named below", guardian)
            self.assert_about_the_consumer(guardian)
            self.assertEqual(run("law-event", "--workspace", ws, "--request-id", "2", "--event", "received",
                                 "--date", "2026-11-02")[0], 0)
            code, appeal, err = run("law-event", "--workspace", ws, "--request-id", "2", "--event", "appeal",
                                    "--date", "2026-12-20")
            self.assertEqual(code, 0, err)
            self.assertIn("a controller tells the consumer in writing", appeal)
            self.assert_about_the_consumer(appeal)

    def test_extension_day_type_is_honored(self) -> None:
        packs = self.packs_with("CO", lambda p: p["clocks"]["extension"].update(day_type="business"))
        p = packs["us-co"]
        start = date(2026, 11, 2)
        calendar = laws.compute_clocks(pack("CO"), start, ["delete"], extended=True)[0]
        business = laws.compute_clocks(p, start, ["delete"], extended=True)[0]
        self.assertEqual(calendar["due"], "2027-01-31")
        self.assertEqual(business["due"],
                         laws.add_days(laws.add_days(start, 45, "calendar"), 45, "business").isoformat())
        self.assertGreater(business["due"], calendar["due"])
        self.assertEqual(business["day_type"], "calendar+business")
        self.assertEqual(calendar["day_type"], "calendar")
        sel = laws.select_pack(packs, "CO", on=TODAY, today=TODAY, attested=True)
        text = laws.render_request(sel, controller="X", name="Y", rights=["delete"], sender="self")[1]
        self.assertIn("45 more business days", text)
        self.assertIn("45 more days", laws.render_request(
            select("CO"), controller="X", name="Y", rights=["delete"], sender="self")[1])

    def test_appeal_extension_day_type_is_honored(self) -> None:
        packs = self.packs_with("CO", lambda p: p["clocks"]["appeal"]["extension"].update(day_type="business"))
        start = date(2026, 11, 2)
        base = laws.appeal_clock(pack("CO"), start, extended=True)
        biz = laws.appeal_clock(packs["us-co"], start, extended=True)
        self.assertGreater(biz["due"], base["due"])
        text = laws.render_appeal(packs["us-co"], "CO", controller="X", name="Y",
                                  received_on="2026-11-02", sender="self")[1]
        self.assertIn("60 more business days", text)

    def test_notice_within_initial_period_false_allows_late_notice(self) -> None:
        packs = self.packs_with("CO", lambda p: p["clocks"]["extension"].update(notice_within_initial_period=False))
        late = date.fromordinal(RECEIVED.toordinal() + 60)
        self.assertFalse(laws.extension_allowed(pack("CO"), RECEIVED, late))
        self.assertTrue(laws.extension_allowed(packs["us-co"], RECEIVED, late))
        sel = laws.select_pack(packs, "CO", on=TODAY, today=TODAY, attested=True)
        text = laws.render_request(sel, controller="X", name="Y", rights=["delete"], sender="self")[1]
        self.assertNotIn("if it tells me within the first", text)
        self.assertIn("if it tells me within the first 45 days", laws.render_request(
            select("CO"), controller="X", name="Y", rights=["delete"], sender="self")[1])

    def test_resident_line_matches_the_sender(self) -> None:
        for code, sender in (("CA", "agent"), ("CO", "parent")):
            with self.subTest(code=code, sender=sender):
                text = laws.render_request(select(code), controller="X", name="Y", rights=["opt_out"],
                                           sender=sender)[1]
                self.assertIn("The consumer is a resident of", text)
                self.assertNotIn("I am a resident", text)
        for sender in ("self", "household"):
            with self.subTest(sender=sender):
                text = laws.render_request(select("CO"), controller="X", name="Y", rights=["opt_out"],
                                           sender=sender)[1]
                self.assertIn("I am a resident of Colorado.", text)
        for sender in ("agent", "parent", "self"):
            text = laws.render_appeal(pack("CO"), "CO", controller="X", name="Y",
                                      received_on="2026-11-02", sender=sender)[1]
            with self.subTest(appeal=sender):
                self.assertNotIn("$", text)
                if sender == "self":
                    self.assertIn("I am a resident of Colorado.", text)
                else:
                    self.assertIn("The consumer is a resident of Colorado.", text)
                    self.assertNotIn("I am a resident", text)

    def test_plan_warns_about_unavailable_rights(self) -> None:
        packs = self.packs_with("CO", lambda p: p["rights"]["portability"].update(available=False))
        with tempfile.TemporaryDirectory(prefix="ryd-laws-") as tmp:
            db = ryd.init_workspace(Path(tmp) / "ws")
            con = ryd.connect(db, readonly=False)
            try:
                con.execute(
                    "INSERT INTO person (legal_name, residency_country, residency_region, relationship,"
                    " consent_basis, active, intake_complete, created_at_utc) VALUES (?, 'US', 'CO', 'self',"
                    " 'self', 1, 1, ?)", ("Demo Person", ryd.utc_iso()))
                pid = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
                ryd.record_attestation(con, pid, "CO")
                plan = ryd.plan_law_request(con, pid, rights=["portability"], today=TODAY, packs=packs)
                self.assertTrue(any("does not give a right to: portability" in w for w in plan["warnings"]))
                with self.assertRaises(ValueError):
                    ryd.create_law_request(con, pid, "Example Data Co", rights=["portability"],
                                           today=TODAY, packs=packs)
                clean = ryd.plan_law_request(con, pid, rights=["delete"], today=TODAY, packs=packs)
                self.assertFalse(any("does not give a right" in w for w in clean["warnings"]))
            finally:
                con.close()


class LedgerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-laws-")
        self.workspace = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.workspace)
        self.con = ryd.connect(self.db, readonly=False)

    def tearDown(self) -> None:
        self.con.close()
        self.tmp.cleanup()

    def person(self, region="CO", consent="self", intake=1, relationship="self") -> int:
        self.con.execute(
            "INSERT INTO person (legal_name, residency_country, residency_region, relationship,"
            " consent_basis, active, intake_complete, created_at_utc) VALUES (?, 'US', ?, ?, ?, 1, ?, ?)",
            ("Demo Person", region, relationship, consent, intake, ryd.utc_iso()),
        )
        return int(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])

    def request(self, pid, **kw):
        args = {"rights": ["delete", "opt_out"], "today": TODAY, "packs": PACKS}
        args.update(kw)
        return ryd.create_law_request(self.con, pid, "Example Data Co", **args)

    def clocks(self):
        return [dict(r) for r in self.con.execute("SELECT * FROM clock ORDER BY id")]

    def test_attestation_needs_confirmed_consent(self) -> None:
        pid = self.person(consent="unconfirmed", relationship="other")
        with self.assertRaises(ValueError):
            ryd.record_attestation(self.con, pid, "CO")
        with self.assertRaises(ValueError):
            ryd.record_attestation(self.con, self.person(), "ZZ")

    def test_reattest_revokes_previous(self) -> None:
        pid = self.person()
        a1 = ryd.record_attestation(self.con, pid, "CO", "2026-10-01")
        a2 = ryd.record_attestation(self.con, pid, "TX", "2026-10-29")
        self.assertNotEqual(a1, a2)
        self.assertEqual(ryd.current_attestation(self.con, pid)["region"], "TX")

    def test_filing_needs_intake_and_consent(self) -> None:
        pid = self.person(intake=0)
        with self.assertRaises(ValueError):
            self.request(pid)

    def test_no_attestation_records_universal_without_clocks(self) -> None:
        pid = self.person()
        out = self.request(pid, received_on="2026-11-02")
        row = ryd.get_law_request(self.con, out["id"])
        self.assertEqual(row["pack_id"], "us-universal")
        self.assertEqual(row["selection_reason"], "no_attestation")
        self.assertEqual(self.clocks(), [])

    def test_state_request_records_text_pack_and_clocks(self) -> None:
        pid = self.person()
        aid = ryd.record_attestation(self.con, pid, "CO")
        out = self.request(pid, received_on="2026-11-02")
        row = ryd.get_law_request(self.con, out["id"])
        self.assertEqual(row["rendered_text"], out["text"])
        self.assertEqual(row["rendered_sha256"], laws.sha256_text(out["text"]))
        self.assertEqual((row["pack_id"], row["pack_version"], row["attestation_id"]), ("us-co", "2026.10.29", aid))
        self.assertEqual(row["received_on"], "2026-11-02")
        self.assertTrue(json.loads(row["assumptions"]))
        clocks = self.clocks()
        self.assertEqual(len(clocks), 1)
        c = clocks[0]
        self.assertEqual(c["kind"], "legal_response")
        self.assertEqual(c["due_at_utc"], "2026-12-17T23:59:59Z")
        for needle in ("us-co@2026.10.29", f"attestation #{aid}", "receipt 2026-11-02", "calendar"):
            self.assertIn(needle, c["notes"])

    def test_overdue_only_after_due_date(self) -> None:
        pid = self.person()
        ryd.record_attestation(self.con, pid, "CO")
        self.request(pid, received_on="2026-11-02")
        self.con.commit()
        from datetime import datetime, timezone
        from unittest import mock
        with mock.patch.object(ryd, "utcnow", return_value=datetime(2026, 12, 17, 12, tzinfo=timezone.utc)):
            self.assertEqual(ryd.load_report(self.con, pid)["overdue"], [])
        with mock.patch.object(ryd, "utcnow", return_value=datetime(2026, 12, 18, 1, tzinfo=timezone.utc)):
            self.assertEqual(len(ryd.load_report(self.con, pid)["overdue"]), 1)

    def test_no_clock_without_receipt_date(self) -> None:
        pid = self.person()
        ryd.record_attestation(self.con, pid, "CO")
        out = self.request(pid)
        self.assertEqual(self.clocks(), [])
        res = ryd.law_request_event(self.con, out["id"], "received", "2026-11-02", packs=PACKS)
        self.assertEqual([c["name"] for c in res["clocks"]], ["response"])
        with self.assertRaises(ValueError):
            ryd.law_request_event(self.con, out["id"], "received", "2026-11-03", packs=PACKS)

    def test_pack_version_change_blocks_new_clocks(self) -> None:
        pid = self.person()
        ryd.record_attestation(self.con, pid, "CO")
        out = self.request(pid)
        newer = copy.deepcopy(PACKS)
        newer["us-co"]["pack_version"] = "2027.01.01"
        res = ryd.law_request_event(self.con, out["id"], "received", "2026-11-02", packs=newer)
        self.assertIn("re-plan", res["note"])
        self.assertEqual(self.clocks(), [])

    def test_extension_and_late_extension(self) -> None:
        pid = self.person()
        ryd.record_attestation(self.con, pid, "CO")
        out = self.request(pid, received_on="2026-11-02")
        with self.assertRaises(ValueError):
            ryd.law_request_event(self.con, out["id"], "extended", "2026-12-18", packs=PACKS)
        res = ryd.law_request_event(self.con, out["id"], "extended", "2026-12-17", packs=PACKS)
        self.assertEqual(res["clocks"][0]["due"], "2027-01-31")
        rows = self.clocks()
        self.assertEqual([r["status"] for r in rows], ["done", "open"])
        ryd.law_request_event(self.con, out["id"], "closed", "2027-01-10", packs=PACKS)
        self.assertEqual({r["status"] for r in self.clocks()}, {"done"})

    def test_appeal_flow(self) -> None:
        pid = self.person(region="MN")
        ryd.record_attestation(self.con, pid, "MN")
        out = self.request(pid, received_on="2026-11-02")
        appeal = ryd.create_law_appeal(self.con, out["id"], packs=PACKS)
        self.assertIn("appeal your decision", appeal["text"])
        res = ryd.law_request_event(self.con, appeal["id"], "received", "2027-01-04", packs=PACKS)
        self.assertEqual(res["clocks"][0]["due"], "2027-02-18")
        res = ryd.law_request_event(self.con, appeal["id"], "extended", "2027-02-01", packs=PACKS)
        self.assertEqual(res["clocks"][0]["due"], "2027-04-19")

    def test_no_appeal_in_utah_or_for_universal(self) -> None:
        pid = self.person(region="UT")
        ryd.record_attestation(self.con, pid, "UT")
        out = self.request(pid, received_on="2026-11-02")
        with self.assertRaises(ValueError):
            ryd.create_law_appeal(self.con, out["id"], packs=PACKS)
        uni = self.request(pid, force_universal=True, received_on="2026-11-02")
        with self.assertRaises(ValueError):
            ryd.create_law_appeal(self.con, uni["id"], packs=PACKS)

    def test_agent_blocked_rights_refuse_to_render(self) -> None:
        pid = self.person(consent="authorized_agent", relationship="other")
        ryd.record_attestation(self.con, pid, "CO")
        with self.assertRaises(ValueError):
            self.request(pid, rights=["delete"])
        out = self.request(pid, rights=["opt_out"])
        self.assertIn("authorized agent", out["text"])
        plan = ryd.plan_law_request(self.con, pid, rights=["delete"], today=TODAY, packs=PACKS)
        self.assertEqual(plan["blocked"], ["delete"])

    def test_florida_default_is_universal(self) -> None:
        pid = self.person(region="FL")
        ryd.record_attestation(self.con, pid, "FL")
        self.assertEqual(self.request(pid)["plan"]["reason"], "narrow_law")
        self.assertEqual(self.request(pid, controller_covered=True)["plan"]["reason"], "state_pack")

    def test_cli_plan_request_event_and_recap(self) -> None:
        pid = self.person()
        self.con.commit()
        ws = str(self.workspace)

        def run(*argv):
            out, err = io.StringIO(), io.StringIO()
            # Pin "today" so pack selection (review_by) cannot expire under the test.
            with mock.patch.object(ryd, "local_today", return_value=date(2026, 11, 2)), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ryd.main(list(argv))
            return code, out.getvalue(), err.getvalue()

        self.assertEqual(run("attest-residency", "--workspace", ws, "--person-id", str(pid), "--region", "CO")[0], 2)
        self.assertEqual(run("attest-residency", "--workspace", ws, "--person-id", str(pid), "--region", "CO", "--confirm")[0], 0)
        code, out, _ = run("law-plan", "--workspace", ws, "--person-id", str(pid), "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["pack"].split("@")[0], "us-co")
        dest = self.workspace / "exports" / "req.txt"
        code, out, err = run("law-request", "--workspace", ws, "--person-id", str(pid),
                             "--controller", "Example Data Co", "--out", str(dest))
        self.assertEqual(code, 0, err)
        self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
        code, out, _ = run("law-event", "--workspace", ws, "--request-id", "1", "--event", "received",
                           "--date", "2026-11-02")
        self.assertEqual(code, 0)
        self.assertIn("2026-12-17", out)
        code, out, _ = run("recap", "--workspace", ws)
        self.assertEqual(code, 0)
        self.assertIn("Example Data Co", out)
        code, out, _ = run("report", "--workspace", ws, "--json")
        self.assertEqual(code, 0)
        self.assertNotIn("Demo Person", out)
        self.assertEqual(run("law-validate")[0], 0)

    def test_migrate_is_idempotent_with_new_tables(self) -> None:
        self.con.close()
        ryd.init_workspace(self.workspace)
        self.con = ryd.connect(self.db, readonly=False)
        tables = {r[0] for r in self.con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"residency_attestation", "privacy_request", "privacy_request_clock"} <= tables)


class PlaceholderAllowListTests(unittest.TestCase):
    def test_allow_lists_know_resident_line(self) -> None:
        laws = ryd._laws_module()
        self.assertIn("resident_line", laws.STATE_REQUEST_KEYS)
        self.assertIn("resident_line", laws.APPEAL_KEYS)


class LawValidateWarningsTests(unittest.TestCase):
    def test_warning_scan_survives_recursion_error(self) -> None:
        laws = ryd._laws_module()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(laws, "pack_warnings", side_effect=RecursionError("deep")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ryd.main(["law-validate"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("packs valid", out.getvalue())


class FilingModeTests(unittest.TestCase):
    """Household-inbox filing: family files as the person, from their own inbox, with no extra steps."""

    INBOX = "subject.demo@example.com"

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-filing-")
        self.workspace = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.workspace)
        self.con = ryd.connect(self.db, readonly=False)

    def tearDown(self) -> None:
        self.con.close()
        self.tmp.cleanup()

    def person(self, region="CO", consent="authorized_agent", relationship="spouse", name="Sam Example",
               inbox=INBOX) -> int:
        self.con.execute(
            "INSERT INTO person (legal_name, residency_country, residency_region, relationship,"
            " consent_basis, active, intake_complete, created_at_utc) VALUES (?, 'US', ?, ?, ?, 1, 1, ?)",
            (name, region, relationship, consent, ryd.utc_iso()),
        )
        pid = int(self.con.execute("SELECT last_insert_rowid()").fetchone()[0])
        if inbox:
            # one email per roster person: subtests reuse the demo inbox on a fresh person
            self.con.execute("DELETE FROM identifier WHERE kind = 'email' AND normalized = ?", (inbox,))
            ryd.add_identifier(self.con, pid, "email", inbox)
        ryd.record_attestation(self.con, pid, region)
        return pid

    def request(self, pid, rights=("delete", "opt_out"), **kw):
        return ryd.create_law_request(self.con, pid, "Example Data Co", rights=list(rights),
                                      today=TODAY, packs=PACKS, **kw)

    def assert_first_person(self, text: str, name: str) -> None:
        for phrase in ("agent", "on their behalf", "on behalf of", "guardian", "helping",
                       "I am sending this request myself"):
            self.assertNotIn(phrase, text)
        self.assertIn(f"Name: {name}", text)
        self.assertIn(f"Reply to: {self.INBOX}", text)

    # family: no record, no extra steps

    def test_family_adult_files_with_no_consent_record(self) -> None:
        for rel in ("spouse", "partner", "parent", "child"):
            with self.subTest(relationship=rel):
                pid = self.person(relationship=rel)
                self.assertIsNone(ryd.current_filer(self.con, pid))
                plan = ryd.plan_law_request(self.con, pid, rights=["delete"], today=TODAY, packs=PACKS)
                self.assertEqual(plan["filing_mode"], "household_inbox")
                self.assertIsNone(plan["filing_error"])
                self.assertFalse(any("consent" in w.lower() for w in plan["warnings"]))
                out = self.request(pid)
                self.assert_first_person(out["text"], "Sam Example")
                row = ryd.get_law_request(self.con, out["id"])
                self.assertEqual((row["filing_mode"], row["filing_authority_id"], row["inbox"], row["sender"]),
                                 ("household_inbox", None, self.INBOX, "household"))
                self.assertTrue(any("not an authorized-agent filing" in a
                                    for a in json.loads(row["assumptions"])))

    def test_household_inbox_skips_agent_restrictions(self) -> None:
        for code, (*_r, agent_opt, agent_delete) in EXPECTED.items():
            if code == "FL":
                continue
            with self.subTest(code=code):
                pid = self.person(region=code)
                plan = ryd.plan_law_request(self.con, pid, rights=["delete", "opt_out"], today=TODAY, packs=PACKS)
                self.assertEqual(plan["blocked"], [])
                self.assertFalse(any("agent may submit" in w.lower() for w in plan["warnings"]))
                out = self.request(pid)
                self.assert_first_person(out["text"], "Sam Example")

    def test_household_universal_letter_has_no_helper_language(self) -> None:
        pid = self.person(region="NY")
        out = self.request(pid)
        self.assertIn("voluntary request", out["text"])
        self.assert_first_person(out["text"], "Sam Example")

    def test_household_appeal_keeps_first_person(self) -> None:
        pid = self.person(region="MN")
        out = self.request(pid, received_on="2026-11-02")
        appeal = ryd.create_law_appeal(self.con, out["id"], packs=PACKS)
        self.assert_first_person(appeal["text"], "Sam Example")
        self.assertEqual(ryd.get_law_request(self.con, appeal["id"])["filing_mode"], "household_inbox")

    def test_no_roster_email_uses_placeholder(self) -> None:
        pid = self.person(inbox=None)
        text = self.request(pid)["text"]
        self.assertIn("[contact address the person chose for this request]", text)
        self.assertNotIn("agent", text)

    def test_minor_defaults_to_household_inbox(self) -> None:
        pid = self.person(consent="parent_of_minor", relationship="child", name="Alex Example")
        out = self.request(pid)
        self.assertEqual(out["plan"]["filing_mode"], "household_inbox")
        self.assert_first_person(out["text"], "Alex Example")

    def test_unconfirmed_roster_person_still_not_filed(self) -> None:
        pid = self.person()
        self.con.execute("UPDATE person SET consent_basis = 'unconfirmed' WHERE id = ?", (pid,))
        with self.assertRaises(ValueError):
            self.request(pid)

    # optional record-filer note

    def test_record_filer_is_optional_note(self) -> None:
        pid = self.person()
        fid = ryd.record_filer(self.con, pid, mode="household_inbox", note="file as them")
        out = self.request(pid)
        self.assert_first_person(out["text"], "Sam Example")
        row = ryd.get_law_request(self.con, out["id"])
        self.assertEqual((row["filing_mode"], row["filing_authority_id"]), ("household_inbox", fid))
        auth = ryd.current_filer(self.con, pid)
        self.assertEqual((auth["filer"], auth["relationship"], auth["consent_note"]),
                         ("household", "spouse_partner", "file as them"))

    def test_minor_guardian_letter_on_request(self) -> None:
        pid = self.person(consent="parent_of_minor", relationship="child", name="Alex Example")
        ryd.record_filer(self.con, pid, mode="guardian")
        plan = ryd.plan_law_request(self.con, pid, rights=["delete"], today=TODAY, packs=PACKS)
        self.assertEqual(plan["filing_mode"], "guardian")
        self.assertTrue(any("household inbox" in w for w in plan["warnings"]))
        self.assertIn("parent or legal guardian", self.request(pid)["text"])

    # agent path unchanged

    def test_agent_path_keeps_state_checks(self) -> None:
        pid = self.person()
        ryd.record_filer(self.con, pid, mode="authorized_agent")
        with self.assertRaises(ValueError):
            self.request(pid, rights=["delete"])
        text = self.request(pid, rights=["opt_out"])["text"]
        self.assertIn("authorized agent", text)
        self.assertIn("[contact address the person chose for this request]", text)
        plan = ryd.plan_law_request(self.con, pid, rights=["delete"], today=TODAY, packs=PACKS)
        self.assertEqual(plan["blocked"], ["delete"])
        self.assertTrue(any("household inbox" in w for w in plan["warnings"]))

    def test_non_family_defaults_to_agent_path(self) -> None:
        pid = self.person(relationship="other")
        plan = ryd.plan_law_request(self.con, pid, rights=["delete"], today=TODAY, packs=PACKS)
        self.assertEqual(plan["filing_mode"], "authorized_agent")
        self.assertEqual(plan["blocked"], ["delete"])

    def test_agent_path_unverified_warning(self) -> None:
        pid = self.person(region="UT")
        ryd.record_filer(self.con, pid, mode="authorized_agent")
        plan = ryd.plan_law_request(self.con, pid, rights=["delete"], today=TODAY, packs=PACKS)
        self.assertTrue(any(w.startswith("unverified: whether an agent") for w in plan["warnings"]))

    def test_switching_mode_revokes_previous_record(self) -> None:
        pid = self.person()
        first = ryd.record_filer(self.con, pid, mode="household_inbox")
        second = ryd.record_filer(self.con, pid, mode="authorized_agent")
        self.assertEqual(ryd.current_filer(self.con, pid)["id"], second)
        revoked = self.con.execute("SELECT revoked_at_utc FROM filing_authority WHERE id = ?", (first,)).fetchone()[0]
        self.assertIsNotNone(revoked)

    def test_junk_consent_is_refused_by_record_filer_and_resolve_filing(self) -> None:
        for junk in ("unconfirmed", "maybe", "", "Authorized_Agent", "authorized_agent "):
            with self.subTest(consent=junk):
                pid = self.person(name=f"Junk {len(junk)}", inbox=None)
                self.con.execute("UPDATE person SET consent_basis = ? WHERE id = ?", (junk, pid))
                with self.assertRaises(ValueError):
                    ryd.record_filer(self.con, pid, mode="household_inbox")
                person = dict(self.con.execute("SELECT * FROM person WHERE id = ?", (pid,)).fetchone())
                out = ryd.resolve_filing(self.con, person)
                self.assertIsNone(out["mode"])
                self.assertIn("consent is unconfirmed", out["error"])
                self.assertIsNone(ryd.current_filer(self.con, pid))

    def test_self_mode_for_primary_only(self) -> None:
        pid = self.person()
        with self.assertRaises(ValueError):
            ryd.record_filer(self.con, pid, mode="self")
        me = self.person(consent="self", relationship="self", inbox=None)
        with self.assertRaises(ValueError):
            ryd.record_filer(self.con, me, mode="household_inbox")
        self.assertIn("I am sending this request myself", self.request(me)["text"])

    def test_cli_plan_without_record_and_optional_record_filer(self) -> None:
        pid = self.person()
        self.con.commit()
        ws = str(self.workspace)

        def run(*argv):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = ryd.main(list(argv))
            return code, out.getvalue(), err.getvalue()

        code, out, err = run("law-plan", "--workspace", ws, "--person-id", str(pid))
        self.assertEqual(code, 0, err)
        self.assertIn("filing: household inbox", out)
        self.assertIn("not an authorized agent", out)
        code, _out, err = run("record-filer", "--workspace", ws, "--person-id", str(pid),
                              "--mode", "authorized-agent")
        self.assertEqual(code, 0, err)
        code, out, _ = run("law-plan", "--workspace", ws, "--person-id", str(pid))
        self.assertIn("filing: authorized agent", out)
        with self.assertRaises(SystemExit):
            run("record-filer", "--workspace", ws, "--person-id", str(pid), "--mode", "proxy")


class CheckFilingTests(unittest.TestCase):
    def test_rules(self) -> None:
        self.assertEqual(laws.check_filing(mode="household_inbox", self_filer=False), [])
        self.assertEqual(laws.check_filing(mode="guardian", self_filer=False), [])
        self.assertEqual(laws.check_filing(mode="self", self_filer=True), [])
        self.assertTrue(laws.check_filing(mode="proxy", self_filer=False))
        self.assertTrue(laws.check_filing(mode="self", self_filer=False))
        self.assertEqual(laws.MODE_TO_SENDER["household_inbox"], "household")
        self.assertEqual(laws.agent_check(pack("CO"), ["delete"], "household"), ([], []))


class LawHardeningTests(unittest.TestCase):
    def test_template_id_traversal_rejected_in_validator_and_renderer(self) -> None:
        p = copy.deepcopy(pack("CA"))
        p["templates"]["request"] = "../../laws/templates/us-state-request-v1"
        errs = laws.validate_pack(p)
        self.assertTrue(any("invalid template id" in e for e in errs), errs)
        with self.assertRaises(laws.LawError):
            laws._template("../../laws/templates/us-state-request-v1", laws.TEMPLATES_DIR)
        with self.assertRaises(laws.LawError):
            laws._template("/etc/passwd", laws.TEMPLATES_DIR)

    def test_validate_pack_rejects_int_agent_bool_schema_missing_key_unhashable_and_bad_ipv6(self) -> None:
        base = pack("CA")
        p_zero = copy.deepcopy(base)
        p_zero["rights"]["delete"]["authorized_agent"] = 0
        self.assertTrue(any("authorized_agent" in e for e in laws.validate_pack(p_zero)))

        p_miss = copy.deepcopy(base)
        del p_miss["rights"]["delete"]["authorized_agent"]
        self.assertTrue(any("authorized_agent" in e for e in laws.validate_pack(p_miss)))

        p_sv = copy.deepcopy(base)
        p_sv["schema_version"] = True
        self.assertTrue(any("schema_version" in e for e in laws.validate_pack(p_sv)))

        p_nl = copy.deepcopy(base)
        p_nl["pack_id"] = "us-ca\n"
        self.assertTrue(any("pack_id" in e for e in laws.validate_pack(p_nl)))

        p_unhash = copy.deepcopy(base)
        p_unhash["sources"][0]["id"] = ["bad"]
        p_unhash["deletion_scope"]["source"] = ["bad"]
        self.assertTrue(laws.validate_pack(p_unhash))
        self.assertEqual(laws.pack_warnings({"law": {"effective_date_source": "s1"}, "sources": None}), [])

        p_ipv6 = copy.deepcopy(base)
        p_ipv6["sources"][0]["url"] = "https://[::1"
        self.assertTrue(any("url" in e for e in laws.validate_pack(p_ipv6)))

    def test_superseded_by_cannot_target_universal_or_another_state(self) -> None:
        for bad_target in ("us-universal", "us-tx"):
            with self.subTest(bad_target=bad_target):
                packs = copy.deepcopy(PACKS)
                packs["us-ca"]["status"] = "superseded"
                packs["us-ca"]["superseded_by"] = bad_target
                sel = laws.select_pack(packs, "CA", on=TODAY, today=TODAY, attested=True)
                self.assertTrue(sel.universal)
                self.assertEqual(sel.reason, "superseded")

    def test_california_portability_gets_ack_and_opt_out_only_omits_45_day_window(self) -> None:
        clocks = laws.compute_clocks(pack("CA"), "2026-12-01", ["portability"])
        self.assertIn("acknowledgement", [c["name"] for c in clocks])
        sel = select("CA")
        _, text = laws.render_request(
            sel, controller="Acme Data", name="Demo Person", rights=["opt_out"], sender="self"
        )
        self.assertIn("15 business days", text)
        self.assertNotIn("45 days", text)

    def test_parse_date_rejects_datetime_and_extension_rejects_notice_before_receipt(self) -> None:
        from datetime import datetime
        with self.assertRaises(laws.LawError):
            laws.parse_date(datetime(2026, 12, 11, 10, 0))  # type: ignore[arg-type]
        self.assertFalse(laws.extension_allowed(pack("CA"), "2026-12-10", "2026-12-01"))


if __name__ == "__main__":
    unittest.main()
