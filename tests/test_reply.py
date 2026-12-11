# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Reply classification, escalation clocks, and proof of removal. Synthetic people only."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
SPEC = importlib.util.spec_from_file_location("ryd", REPO / "scripts" / "ryd.py")
assert SPEC and SPEC.loader
ryd = importlib.util.module_from_spec(SPEC)
sys.modules["ryd"] = ryd
SPEC.loader.exec_module(ryd)
import ryd_laws  # noqa: E402
import ryd_reply  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "replies"
CLASSES = (
    "removed", "no_record", "needs_id", "use_form", "verify_link",
    "needs_more_info", "bounced", "acknowledged", "refused", "unknown",
)


def _person(con: sqlite3.Connection, *, region: str = "CA", name: str = "Sam Example") -> int:
    con.execute(
        """
        INSERT INTO person (
          legal_name, residency_country, residency_region, timezone,
          relationship, consent_basis, active, drop_filed, intake_complete, created_at_utc
        ) VALUES (?, 'US', ?, 'UTC', 'self', 'self', 1, 0, 1, ?)
        """,
        (name, region, ryd.utc_iso()),
    )
    pid = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
    ryd.record_attestation(con, pid, region, "2026-01-01")
    con.execute(
        "INSERT INTO identifier (person_id, kind, value, normalized, scan) VALUES (?, 'email', ?, ?, 1)",
        (pid, "sam.example@example.com", "sam.example@example.com"),
    )
    return pid


def _broker(con: sqlite3.Connection, name: str = "Example Broker") -> int:
    bid = ryd.broker_id_for(con, name)
    con.execute(
        "UPDATE broker SET optout_url = ? WHERE id = ?",
        ("https://example.com/optout", bid),
    )
    return bid


def _listing(con: sqlite3.Connection, person_id: int, broker_id: int) -> int:
    now = ryd.utc_iso()
    con.execute(
        """
        INSERT INTO listing (
          person_id, broker_id, url, status, created_at_utc, updated_at_utc
        ) VALUES (?, ?, 'https://example.com/people/sam-example', 'filed', ?, ?)
        """,
        (person_id, broker_id, now, now),
    )
    return int(con.execute("SELECT last_insert_rowid()").fetchone()[0])


class ClassifyTests(unittest.TestCase):
    def test_every_class_fixture(self) -> None:
        for cls in CLASSES:
            text = (FIXTURES / f"{cls}.txt").read_text(encoding="utf-8")
            got = ryd_reply.classify(text)
            self.assertEqual(got["reply_class"], cls, got)
            if cls == "unknown":
                self.assertEqual(got["matched_phrases"], [])
            else:
                self.assertTrue(got["matched_phrases"], cls)
            again = ryd_reply.classify(text)
            self.assertEqual(again, got)

    def test_negated_removal_is_not_removed(self) -> None:
        got = ryd_reply.classify("Your listing has not been removed.")
        self.assertNotEqual(got["reply_class"], "removed")
        self.assertNotIn("removed", {row["reply_class"] for row in got["also_matched"]})

    def test_removal_wins_over_a_verify_sentence_and_keeps_the_phrase(self) -> None:
        text = (
            "We have removed your listing for Sam Example. "
            "Please click this link to verify your email: https://www.example.com/v"
        )
        got = ryd_reply.classify(text)
        self.assertEqual(got["reply_class"], "removed")
        self.assertIn("we have removed", got["matched_phrases"])
        self.assertIn("verify_link", {row["reply_class"] for row in got["also_matched"]})
        self.assertEqual(ryd_reply.status_for(got), "claimed_removed")

    def test_bounce_beats_a_quoted_removal(self) -> None:
        text = "Undeliverable. Your message was not delivered. Original text: we have removed your listing."
        got = ryd_reply.classify(text)
        self.assertEqual(got["reply_class"], "bounced")

    def test_eml_file_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bounce.eml"
            path.write_text((FIXTURES / "bounced.txt").read_text(encoding="utf-8"), encoding="utf-8")
            text, domain = ryd_reply.read_message(path)
        self.assertIn("example.com", domain)
        self.assertEqual(ryd_reply.classify(text)["reply_class"], "bounced")

    def test_link_check_accepts_only_the_broker_host(self) -> None:
        text = "\n".join((
            "Click this link to verify your email: https://www.example.com/optout/confirm?token=sample",
            "https://bit.ly/sample",
            "https://evil.example.net/phish",
        ))
        rows = {row["host"]: row for row in ryd_reply.check_links(text, ["https://example.com/optout"])}
        self.assertTrue(rows["example.com"]["ok_to_open"])
        self.assertFalse(rows["bit.ly"]["ok_to_open"])
        self.assertIn("shortener", rows["bit.ly"]["reason"])
        self.assertFalse(rows["evil.example.net"]["ok_to_open"])
        bare = ryd_reply.check_links("https://example.com/a", [])
        self.assertFalse(bare[0]["ok_to_open"])
        self.assertIn("unverified", bare[0]["reason"])


class LoopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-reply-")
        self.ws = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.ws)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def connect(self) -> sqlite3.Connection:
        return ryd.connect(self.db, readonly=False)

    def seed(self, *, region: str = "CA") -> tuple[int, int, int]:
        with self.connect() as con:
            pid = _person(con, region=region)
            bid = _broker(con)
            lid = _listing(con, pid, bid)
            con.commit()
        return pid, bid, lid

    def test_removed_is_a_claim_until_recheck_and_reopens(self) -> None:
        pid, bid, lid = self.seed()
        text = (FIXTURES / "removed.txt").read_text(encoding="utf-8")
        with self.connect() as con:
            out = ryd_reply.record_reply(
                con, workspace=self.ws, person_id=pid, broker_id=bid, listing_id=lid,
                text=text, today=date(2026, 3, 1), received_on="2026-01-05",
            )
            con.commit()
            listing = con.execute("SELECT status FROM listing WHERE id = ?", (lid,)).fetchone()[0]
        self.assertEqual(out["reply_class"], "removed")
        self.assertEqual(out["status"], "claimed_removed")
        self.assertIn("has been removed", out["matched_phrases"])
        self.assertEqual(listing, "filed")
        self.assertTrue(Path(out["evidence_path"]).is_file())
        case_id = out["case_id"]
        with self.connect() as con:
            early = ryd_reply.recheck(con, case_id=case_id, outcome="present", today=date(2026, 3, 1))
            con.commit()
            listing = con.execute("SELECT status FROM listing WHERE id = ?", (lid,)).fetchone()[0]
        self.assertEqual(early["previous_status"], "claimed_removed")
        self.assertEqual(early["status"], "reopened")
        self.assertEqual(listing, "leftover")
        with self.connect() as con:
            gone = ryd_reply.recheck(con, case_id=case_id, outcome="missing", today=date(2026, 3, 2))
            con.commit()
            listing = con.execute("SELECT status FROM listing WHERE id = ?", (lid,)).fetchone()[0]
        self.assertEqual(gone["status"], "gone")
        self.assertEqual(listing, "gone")
        with self.connect() as con:
            back = ryd_reply.recheck(con, case_id=case_id, outcome="present", today=date(2026, 4, 1))
            con.commit()
            listing = con.execute("SELECT status FROM listing WHERE id = ?", (lid,)).fetchone()[0]
            case = con.execute("SELECT status FROM broker_case WHERE id = ?", (case_id,)).fetchone()[0]
        self.assertEqual(back["status"], "reopened")
        self.assertEqual(case, "reopened")
        self.assertEqual(listing, "leftover")

    def test_needs_id_never_asks_for_documents(self) -> None:
        pid, bid, _lid = self.seed()
        text = (FIXTURES / "needs_id.txt").read_text(encoding="utf-8")
        with self.connect() as con:
            out = ryd_reply.record_reply(
                con, workspace=self.ws, person_id=pid, broker_id=bid, text=text, today=date(2026, 3, 1),
            )
            con.commit()
        blob = " ".join(out["guidance"]).lower()
        self.assertIn("do not request a government id", blob)
        self.assertIn("payment", blob)
        self.assertNotIn("attach your", blob)
        self.assertNotIn("please send", blob)
        self.assertTrue(out["ask_user"])
        self.assertIsNone(out["next"]["draft_kind"])

    def test_unknown_asks_and_verify_link_is_checked(self) -> None:
        pid, bid, _lid = self.seed()
        with self.connect() as con:
            unknown = ryd_reply.record_reply(
                con, workspace=self.ws, person_id=pid, broker_id=bid,
                text=(FIXTURES / "unknown.txt").read_text(encoding="utf-8"),
                today=date(2026, 3, 1),
            )
            verified = ryd_reply.record_reply(
                con, workspace=self.ws, person_id=pid, broker_id=bid,
                text=(FIXTURES / "verify_link.txt").read_text(encoding="utf-8") + "\nhttps://bit.ly/sample\nhttps://evil.example.net/x",
                today=date(2026, 3, 2),
            )
            con.commit()
        self.assertEqual(unknown["reply_class"], "unknown")
        self.assertTrue(unknown["ask_user"])
        self.assertIn("ask the user", unknown["explanation"].lower())
        hosts = {row["host"]: row["ok_to_open"] for row in verified["links"]}
        self.assertTrue(hosts["example.com"])
        self.assertFalse(hosts["bit.ly"])
        self.assertFalse(hosts["evil.example.net"])
        self.assertTrue(any("do not open" in line.lower() for line in verified["guidance"]))

    def test_filed_privacy_request_is_waiting_on_the_pack_clock(self) -> None:
        pid, _bid, _lid = self.seed()
        with self.connect() as con:
            ryd.create_law_request(
                con, pid, "Example Broker", rights=["delete"], received_on="2026-01-05",
                today=date(2026, 3, 1),
            )
            con.commit()
            queue = ryd_reply.build_queue(con, today=date(2026, 1, 10), person_id=pid)
        item = queue["groups"]["waiting"][0]
        self.assertEqual(item["due_on"], "2026-02-19")
        self.assertTrue(item["due_verified"])
        self.assertIn("1798.130", item["due_basis"])

    def test_calendar_clock_then_escalation_drafts_are_not_sent(self) -> None:
        self.assertEqual(ryd_laws.add_days(date(2026, 1, 5), 45, "calendar").isoformat(), "2026-02-19")
        pid, bid, _lid = self.seed()
        with self.connect() as con:
            opened = ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, received_on="2026-01-05", today=date(2026, 1, 6),
                rights=["delete", "opt_out"],
            )
            con.commit()
            case_id = opened["case_id"]
            waiting = ryd_reply.build_queue(con, today=date(2026, 2, 19), person_id=pid)
            overdue = ryd_reply.prepare_next(con, today=date(2026, 2, 20), person_id=pid)
            con.commit()
        self.assertEqual(waiting["groups"]["waiting"][0]["due_on"], "2026-02-19")
        self.assertTrue(waiting["groups"]["waiting"][0]["due_verified"])
        self.assertIn("calendar", waiting["groups"]["waiting"][0]["due_basis"])
        self.assertEqual(overdue["groups"]["overdue"][0]["draft_kind"], "follow_up")
        draft = overdue["groups"]["overdue"][0]["draft_text"]
        self.assertIn("This is not legal advice.", overdue["groups"]["overdue"][0]["draft_note"])
        self.assertNotIn("This is not legal advice.", draft)
        self.assertNotIn("\u2014", draft)
        self.assertNotIn("--", draft)
        self.assertFalse(overdue["sent"])
        with self.connect() as con:
            sent = ryd_reply.mark_sent(con, case_id=case_id, today=date(2026, 2, 20))
            con.commit()
        self.assertFalse(sent["sent_by_program"])
        self.assertIn("did not send", sent["note"])
        self.assertEqual(sent["due_on"], "2026-04-06")
        self.assertIn("unverified", sent["due_basis"])
        with self.connect() as con:
            still = ryd_reply.build_queue(con, today=date(2026, 4, 6), person_id=pid)
            final = ryd_reply.prepare_next(con, today=date(2026, 4, 7), person_id=pid)
            con.commit()
            ryd_reply.mark_sent(con, case_id=case_id, today=date(2026, 4, 7))
            con.commit()
            regulator = ryd_reply.prepare_next(con, today=date(2026, 5, 23), person_id=pid)
            con.commit()
        self.assertEqual(still["groups"]["waiting"][0]["bucket"], "waiting")
        self.assertEqual(final["groups"]["overdue"][0]["draft_kind"], "final_notice")
        self.assertIn("This is not legal advice.", final["groups"]["overdue"][0]["draft_note"])
        self.assertNotIn("This is not legal advice.", final["groups"]["overdue"][0]["draft_text"])
        self.assertEqual(
            ryd_laws.add_days(date(2026, 4, 7), 45, "calendar").isoformat(), "2026-05-22",
        )
        self.assertEqual(regulator["groups"]["overdue"][0]["draft_kind"], "regulator")
        body = regulator["groups"]["overdue"][0]["draft_text"]
        self.assertIn("This is not legal advice.", regulator["groups"]["overdue"][0]["draft_note"])
        self.assertNotIn("Do not send this unless", body)
        self.assertNotIn("\u2014", body)
        self.assertNotIn("--", body)

    def test_regulator_draft_is_a_clean_letter(self) -> None:
        row = {
            "broker": "Example Broker", "name": "Sam Example",
            "listing_url": "https://x.test/a", "received_on": "2026-01-02",
        }
        known = ryd_reply.render_draft("regulator", {**row, "region": "CA"}, "basis")
        self.assertIn("Subject: Failure to delete personal information: Example Broker, https://x.test/a", known)
        self.assertNotIn(" ,", known)
        self.assertNotIn("  ", known.split("Subject:", 1)[1].splitlines()[0])
        self.assertNotIn("keep the lines", known)
        self.assertNotIn("Log the send time", known)
        self.assertNotIn("DROP IDs", known)
        self.assertNotIn("2026-01-02", known)
        self.assertIn("California resident", known)
        self.assertNotIn("EU/EEA", known)
        self.assertNotIn("\n\n\n", known)
        unknown = ryd_reply.render_draft("regulator", {**row, "region": ""}, "basis")
        for label in ("California resident", "Other US", "EU/EEA", "UK:", "Elsewhere"):
            self.assertIn(label, unknown)
        self.assertNotIn("keep the lines", unknown)

    def test_regulator_basis_is_us_only_for_us_regions_and_placeholders_are_bracketed(self) -> None:
        row = {
            "broker": "Example Broker", "name": "Sam Example",
            "listing_url": "https://x.test/a", "received_on": "2026-01-02",
        }
        for region in ("ON", "EU"):
            text = ryd_reply.render_draft("regulator", {**row, "region": region}, "basis")
            for label in ("California resident", "Other US", "EU/EEA"):
                self.assertIn(label, text, region)
        tx = ryd_reply.render_draft("regulator", {**row, "region": "GA"}, "basis")
        self.assertIn("Other US", tx)
        self.assertNotIn("EU/EEA", tx)
        self.assertNotIn("local ledger", tx)
        self.assertIn("[date and form used]", tx)
        self.assertIn("Fill the bracketed lines", ryd_reply.draft_note("regulator", "basis"))
        # The warning may live in the draft text or, where the approval note is split out, in draft_note.
        note = getattr(ryd_reply, "draft_note", lambda *_: None)("regulator", "basis") or ""
        self.assertIn("Fill the bracketed lines", tx + "\n" + note)

    # Lines of the regulator letter that carry a fact only the person can supply when the ledger
    # does not hold it. Each must be a bracketed fill-in, never a statement.
    FILL_LABELS = ("To:", "Listing URL:", "City / region as listed:", "Other matching detail",
                   "1. Official", "2. Verify", "3. Written", "4. Recheck")

    def assert_non_facts_bracketed(self, letter: str) -> None:
        for label in self.FILL_LABELS:
            lines = [ln for ln in letter.splitlines() if ln.startswith(label)]
            self.assertEqual(len(lines), 1, label)
            self.assertRegex(lines[0], r"\[[^\]]+\]", label)
        for phrase in ("local ledger", "still live", "still shows", "as shown on the listing",
                       "only what the listing already shows"):
            self.assertNotIn(phrase, letter)

    def test_cli_regulator_letter_states_only_what_the_ledger_holds(self) -> None:
        import contextlib
        import io
        from unittest import mock
        with self.connect() as con:
            pid = _person(con, region="IA")
            con.commit()
        ws = str(self.ws)

        def run(*argv):
            out, err = io.StringIO(), io.StringIO()
            # Each step happens on its --on day, so `next` saves its drafts (an --on other than
            # today is a read-only preview).
            day = date.fromisoformat(argv[argv.index("--on") + 1]) if "--on" in argv else date.today()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                    mock.patch.object(ryd._reply_module(), "default_today", lambda: day):
                code = ryd.main(list(argv))
            self.assertEqual(code, 0, err.getvalue())
            return out.getvalue()

        run("law-request", "--workspace", ws, "--person-id", str(pid), "--controller", "Acme Data",
            "--on", "2026-01-02", "--controller-covered")
        run("law-event", "--workspace", ws, "--request-id", "1", "--event", "received", "--date", "2026-01-05")
        run("next", "--workspace", ws, "--on", "2026-04-06")
        run("mark-sent", "--workspace", ws, "--case-id", "1", "--on", "2026-04-06")
        run("next", "--workspace", ws, "--on", "2026-07-06")
        run("mark-sent", "--workspace", ws, "--case-id", "1", "--on", "2026-07-06")
        queue = json.loads(run("next", "--workspace", ws, "--on", "2026-10-05", "--json"))
        item = queue["groups"]["overdue"][0]
        self.assertEqual(item["draft_kind"], "regulator")
        text = item["draft_text"]
        letter = text[text.index("Subject:"):]
        self.assertEqual(letter.splitlines()[0], "Subject: Failure to delete personal information: Acme Data")
        self.assertIn("\nListing URL: [listing URL]\n", letter)
        self.assertIn("4. Recheck of the exact URL: [date of your last check and what it shows]", letter)
        self.assert_non_facts_bracketed(letter)
        basis = letter[letter.index("Legal basis"):letter.index("I am the person")]
        self.assertIn("Iowa", basis)
        self.assertIn("90 days", basis)
        self.assertNotIn("typically 45 days", basis)
        self.assertNotIn("the person's state of residence", basis)
        # The warning may live in the draft text or, where the approval note is split out, in draft_note.
        self.assertIn("Fill the bracketed lines", text + "\n" + (item.get("draft_note") or ""))

    def test_regulator_letter_states_a_live_listing_only_from_a_recorded_recheck(self) -> None:
        row = {"broker": "Example Broker", "name": "Sam Example", "received_on": "2026-01-02",
               "region": "CO", "listing_url": "https://x.test/a"}
        no_check = ryd_reply.render_draft("regulator", row, "basis")
        self.assertIn("Subject: Failure to delete personal information: Example Broker, https://x.test/a", no_check)
        self.assertIn("\nListing URL: https://x.test/a\n", no_check)
        self.assertNotIn("still live", no_check)
        self.assertIn("4. Recheck of the exact URL: [date of your last check and what it shows]", no_check)
        checked = ryd_reply.render_draft(
            "regulator", {**row, "last_recheck": {"on": "2026-03-01", "outcome": "present"}}, "basis")
        self.assertIn("The public listing was still live on 2026-03-01, when it was last checked.", checked)
        self.assertIn("4. Recheck of the exact URL: 2026-03-01, the listing was still shown.", checked)
        no_url = ryd_reply.render_draft(
            "regulator", {**row, "listing_url": None, "last_recheck": {"on": "2026-03-01", "outcome": "present"}},
            "basis")
        self.assertNotIn("still live", no_url)
        self.assertIn("[date of your last check and what it shows]", no_url)
        # The ledger path: a recorded "present" recheck reaches the case context.
        pid, bid, lid = self.seed(region="CO")
        with self.connect() as con:
            opened = ryd_reply.open_filed(con, person_id=pid, broker_id=bid, listing_id=lid,
                                          received_on="2026-01-05", today=date(2026, 1, 6))
            ryd_reply.recheck(con, case_id=opened["case_id"], outcome="present", today=date(2026, 3, 1))
            case = dict(con.execute("SELECT * FROM broker_case WHERE id = ?", (opened["case_id"],)).fetchone())
            ctx = ryd_reply._context_from_case(con, case)
            con.commit()
        self.assertEqual(ctx["last_recheck"], {"on": "2026-03-01", "outcome": "present"})
        self.assertIn("was still live on 2026-03-01", ryd_reply.render_draft("regulator", ctx, "basis"))

    def test_regulator_legal_basis_names_the_state_and_pack_days(self) -> None:
        row = {"broker": "Example Broker", "name": "Sam Example", "received_on": "2026-01-02"}
        iowa = ryd_reply.render_draft("regulator", {**row, "region": "IA", "pack_id": "us-ia"}, "basis")
        self.assertIn("- Iowa resident: the Iowa consumer data protection law (Iowa Code chapter 715D). "
                      "Response clock 90 days (+45 days with notice).", iowa)
        self.assertNotIn("Other US", iowa)
        # A voluntary request still finds the state pack through the region.
        colorado = ryd_reply.render_draft("regulator", {**row, "region": "CO", "pack_id": "us-universal"}, "basis")
        self.assertIn("- Colorado resident: the Colorado Privacy Act (C.R.S. 6-1-1301 et seq.). "
                      "Response clock 45 days (+45 days with notice).", colorado)
        # Generic wording only when no pack is known — never fabricate a 45-day state statute.
        georgia = ryd_reply.render_draft("regulator", {**row, "region": "GA"}, "basis")
        self.assertIn(
            "- Other US: any applicable state consumer privacy law or published privacy policy "
            "(if your state has a statutory response clock, cite it here).",
            georgia,
        )
        self.assertNotIn("typically 45 days", georgia)

    def test_business_day_opt_out_clock(self) -> None:
        expected = ryd_laws.compute_clocks(
            ryd_laws.load_packs()["us-ca"], "2026-01-02", ["opt_out"],
        )[0]
        self.assertEqual(expected["day_type"], "business")
        self.assertEqual(expected["due"], "2026-01-26")
        pid, bid, _lid = self.seed()
        with self.connect() as con:
            ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, received_on="2026-01-02",
                today=date(2026, 1, 3), rights=["opt_out"],
            )
            con.commit()
            early = ryd_reply.build_queue(con, today=date(2026, 1, 26), person_id=pid)
            late = ryd_reply.build_queue(con, today=date(2026, 1, 27), person_id=pid)
        self.assertEqual(early["groups"]["waiting"][0]["due_on"], "2026-01-26")
        self.assertIn("business", early["groups"]["waiting"][0]["due_basis"])
        self.assertTrue(early["groups"]["waiting"][0]["due_verified"])
        self.assertEqual(late["groups"]["overdue"][0]["draft_kind"], "follow_up")

    def test_not_yet_effective_is_unverified_and_does_not_draft(self) -> None:
        pid, bid, _lid = self.seed(region="IN")
        with self.connect() as con:
            ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, received_on="2025-12-01",
                today=date(2025, 12, 2), rights=["delete"],
            )
            con.commit()
            queue = ryd_reply.build_queue(con, today=date(2026, 6, 1), person_id=pid)
        item = queue["groups"]["needs_you"][0]
        self.assertFalse(item["due_verified"])
        self.assertIn("unverified", item["due_basis"])
        self.assertIn("not_yet_effective", item["due_basis"])
        self.assertFalse(item["draft_ready"])
        self.assertIn("no draft", item["action"].lower())

    def test_refusal_drafts_an_appeal_only_where_the_pack_has_one(self) -> None:
        pid, bid, _lid = self.seed(region="OR")
        with self.connect() as con:
            ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, received_on="2026-01-05", today=date(2026, 1, 6),
            )
            out = ryd_reply.record_reply(
                con, workspace=self.ws, person_id=pid, broker_id=bid,
                text=(FIXTURES / "refused.txt").read_text(encoding="utf-8"),
                today=date(2026, 2, 1),
            )
            prepared = ryd_reply.prepare_next(con, today=date(2026, 2, 1), person_id=pid)
            con.commit()
        self.assertEqual(out["reply_class"], "refused")
        appeal = prepared["groups"]["needs_you"][0]
        self.assertEqual(appeal["draft_kind"], "appeal")
        self.assertIn("This is not legal advice.", appeal["draft_note"])
        self.assertNotIn("Do not send this unless", appeal["draft_text"])
        self.assertIn("awaiting", appeal["action"])
        with self.connect() as con:
            ca = _person(con, region="CA", name="Sam Example")
            cab = _broker(con, "Example Two")
            ryd_reply.record_reply(
                con, workspace=self.ws, person_id=ca, broker_id=cab,
                text=(FIXTURES / "refused.txt").read_text(encoding="utf-8"),
                today=date(2026, 2, 1), received_on="2026-01-05",
            )
            prepared_ca = ryd_reply.prepare_next(con, today=date(2026, 2, 1), person_id=ca)
            con.commit()
        ca_item = prepared_ca["groups"]["needs_you"][0]
        self.assertIsNone(ca_item["draft_kind"])
        self.assertIn("appeal", ca_item["action"].lower())
        self.assertNotIn("draft awaiting", ca_item["action"].lower())

    def test_next_view_and_recap_hide_the_reply_body(self) -> None:
        pid, bid, _lid = self.seed()
        secret = "SAMPLE-TOKEN-secret-phrase"
        with self.connect() as con:
            ryd_reply.record_reply(
                con, workspace=self.ws, person_id=pid, broker_id=bid,
                text=f"We have received your request. Reference number {secret}.",
                today=date(2026, 3, 1), received_on="2026-01-05",
            )
            con.commit()
        rc, out, _err = _cli("next", "--workspace", str(self.ws), "--on", "2026-01-20")
        self.assertEqual(rc, 0)
        self.assertIn("Waiting on broker", out)
        self.assertIn("Example Broker", out)
        self.assertNotIn(secret, out)
        self.assertNotIn("sam.example@example.com", out)
        self.assertNotIn("https://example.com/people", out)
        report = ryd.report_from_db(self.db, pid)
        card = __import__("ryd_report").card_model(report, now=ryd.parse_utc("2026-03-01T12:00:00Z"))
        recap = __import__("ryd_report").render_recap(report, card)
        self.assertIn("WHAT'S NEXT", recap)
        self.assertNotIn(secret, recap)
        self.assertNotIn("sam.example@", recap)
        self.assertNotIn("https://", recap)
        self.assertIn("What's next", __import__("ryd_report").render_md(card))
        html = ryd.render_html(report, live=False)
        self.assertIn("What's next", html)
        self.assertNotIn(secret, html)

    def test_cli_refuses_an_incomplete_intake(self) -> None:
        with self.connect() as con:
            con.execute(
                """
                INSERT INTO person (
                  legal_name, residency_country, residency_region, relationship,
                  consent_basis, active, intake_complete, created_at_utc
                ) VALUES ('Sam Example', 'US', 'CA', 'self', 'self', 1, 0, ?)
                """,
                (ryd.utc_iso(),),
            )
            con.commit()
        rc, _out, err = _cli(
            "reply", "--workspace", str(self.ws), "--person-id", "1", "--broker", "Example Broker",
            "--text", "We have received your request.",
        )
        self.assertEqual(rc, 1)
        self.assertIn("intake", err.lower())


def _cli(*argv: str) -> tuple[int, str, str]:
    import contextlib
    import io
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = ryd.main(list(argv))
    return rc, out.getvalue(), err.getvalue()


if __name__ == "__main__":
    unittest.main()
