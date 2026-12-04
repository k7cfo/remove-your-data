# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Regression tests for bugs uncovered during the 6-bot War Room audit."""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ryd  # noqa: E402
import ryd_reply  # noqa: E402
import ryd_report  # noqa: E402


def _srgb_lin(c: int) -> float:
    x = c / 255.0
    return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4


def _contrast(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    l1 = 0.2126 * _srgb_lin(rgb1[0]) + 0.7152 * _srgb_lin(rgb1[1]) + 0.0722 * _srgb_lin(rgb1[2])
    l2 = 0.2126 * _srgb_lin(rgb2[0]) + 0.7152 * _srgb_lin(rgb2[1]) + 0.0722 * _srgb_lin(rgb2[2])
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


class WarRoomBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="ryd-wr-")
        self.ws = Path(self._tmp.name) / "ws"
        self.db = ryd.init_workspace(self.ws)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def connect(self):
        return ryd.connect(self.db, readonly=False)

    def seed_primary(
        self,
        name: str = "Morgan Sample",
        country: str = "US",
        region: str = "CO",
        email: str = "morgan.sample@example.com",
        attest: bool = True,
    ) -> int:
        with self.connect() as con:
            pid = ryd.add_primary_person(con, name, country=country, region=region)
            ryd.add_identifier(con, pid, "email", email)
            if attest and country == "US" and region:
                ryd.record_attestation(con, pid, region, attested_on="2026-09-01")
            ryd.complete_intake(con, pid)
            return pid


class FloridaAndLegalTests(WarRoomBase):
    def test_florida_controller_covered_keeps_45d_clock_and_appeal(self) -> None:
        pid = self.seed_primary(name="Taylor Sample", country="US", region="FL")
        with self.connect() as con:
            bid = ryd.broker_id_for(con, "BigTech Broker")
            lid = ryd.add_listing(
                con, pid, "BigTech Broker", "https://bigtech.example/profile/1",
            )
            req = ryd.create_law_request(
                con, pid, "BigTech Broker",
                rights=["delete"],
                received_on="2026-10-01",
                controller_covered=True,
                today=date(2026, 10, 1),
            )
            row_req = con.execute("SELECT pack_id, universal FROM privacy_request WHERE id = ?", (req["id"],)).fetchone()
            self.assertEqual((row_req["pack_id"], row_req["universal"]), ("us-fl", 0))
            opened = ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, listing_id=lid,
                request_id=req["id"], received_on="2026-10-01", today=date(2026, 10, 1),
            )
            self.assertTrue(opened["next"]["due_verified"])
            self.assertEqual(opened["next"]["due_on"], "2026-11-15")
            ryd_reply.record_reply(
                con, workspace=self.ws, person_id=pid, broker_id=bid,
                case_id=opened["case_id"],
                text="We are unable to fulfill your request and must decline deletion.",
                today=date(2026, 10, 15),
            )
            nxt = ryd_reply.prepare_next(con, today=date(2026, 10, 15), person_id=pid)
            self.assertEqual(nxt["items"][0]["draft_kind"], "appeal")

    def test_on_behalf_appeal_uses_third_person_consumer_wording(self) -> None:
        self.seed_primary(name="Jordan Parent", country="US", region="CO")
        with self.connect() as con:
            cid = ryd.add_family_member(
                con, {"legal_name": "Riley Child", "relationship": "child", "consent_basis": "parent_of_minor",
                      "residency_country": "US", "residency_region": "CO"},
            )
            ryd.record_attestation(con, cid, "CO", attested_on="2026-09-01")
            ryd.record_filer(con, cid, mode="guardian", inbox="morgan.sample@example.com")
            req = ryd.create_law_request(
                con, cid, "AdTech Broker",
                rights=["delete"],
                received_on="2026-10-01",
                today=date(2026, 10, 1),
            )
            appeal = ryd.create_law_appeal(con, req["id"])
            text = appeal["text"]
        self.assertIn("the consumer's privacy request", text)
        self.assertIn("I appeal on the consumer's behalf", text)
        self.assertNotIn("my consumer privacy request", text)
        self.assertNotIn("received my request", text)

    def test_australia_wa_does_not_match_us_washington_pack(self) -> None:
        pid = self.seed_primary(name="Sam Aussie", country="AU", region="WA", attest=False)
        with self.connect() as con:
            bid = ryd.broker_id_for(con, "Global Broker")
            opened = ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, received_on="2026-10-01", today=date(2026, 10, 1),
            )
            self.assertNotIn("RCW", opened["next"]["due_basis"])
            self.assertNotIn("Washington", opened["next"]["due_basis"])

    def test_non_us_regulator_draft_cites_local_privacy_law(self) -> None:
        for country, region, expected_phrase in (
            ("GB", "ENG", "UK GDPR"),
            ("DE", "BE", "GDPR"),
            ("CA", "ON", "Elsewhere: their published privacy policy"),
            ("AU", "NSW", "Elsewhere: their published privacy policy"),
        ):
            with self.subTest(country=country):
                row = {
                    "person_name": "Alex Sample",
                    "broker_name": "DataHub",
                    "listing_url": "https://datahub.example/p/1",
                    "received_on": "2026-10-01",
                    "due_on": "2026-11-01",
                    "due_basis": "30-day statutory window",
                    "country": country,
                    "region": region,
                    "inbox": "alex@example.com",
                    "rights": ["delete"],
                    "sender": "self",
                }
                text = ryd_reply.render_draft("regulator", row, "30-day statutory window", date(2026, 11, 10))
                self.assertIn(expected_phrase, text)
                self.assertNotIn("California", text)
                self.assertNotIn("Other US", text)


class ReplyClassifierAndLifecycleTests(WarRoomBase):
    def test_conditional_and_negated_removals_are_blocked(self) -> None:
        for msg in (
            "We cannot remove your profile until you verify your email.",
            "Your listing will be removed once you click the confirmation link.",
            "Before we remove your data, please submit the web form.",
            "Your request is pending verification; your profile will be deleted after review.",
        ):
            with self.subTest(msg=msg):
                got = ryd_reply.classify(msg)
                self.assertNotEqual(got["reply_class"], "removed")

    def test_outlook_quoted_header_dropped(self) -> None:
        msg = (
            "We have received your request and are reviewing it.\n\n"
            "From: Morgan Sample <morgan@example.com>\n"
            "Sent: Monday, October 5, 2026 9:00 AM\n"
            "To: privacy@broker.example\n"
            "Subject: Re: Deletion\n\n"
            "Please confirm that my listing has been removed.\n"
        )
        self.assertEqual(ryd_reply.classify(msg)["reply_class"], "acknowledged")

    def test_sentence_wide_negated_id_and_disguised_id_phrases(self) -> None:
        self.assertNotEqual(
            ryd_reply.classify(
                "For your protection we never ask customers to email a copy of your driver's license."
            )["reply_class"],
            "needs_id",
        )
        for disguised in (
            "Please upload photo identification to proceed.",
            "We require proof of residency before honoring your request.",
            "Attach a copy of your id to this ticket.",
            "Please verify your identity by uploading a document.",
        ):
            with self.subTest(disguised=disguised):
                self.assertEqual(ryd_reply.classify(disguised)["reply_class"], "needs_id")

    def test_smtp_550_bounce_phrases(self) -> None:
        for bounce in (
            "550 5.1.1 <privacy@broker.example>: Recipient address rejected",
            "Delivery failed: 550 No such user here",
            "Remote server returned: mailbox unavailable",
            "Message bounced: recipient rejected by remote host",
        ):
            with self.subTest(bounce=bounce):
                self.assertEqual(ryd_reply.classify(bounce)["reply_class"], "bounced")

    def test_long_unknown_plain_part_falls_back_to_html(self) -> None:
        long_boilerplate = (
            "Notice: This automated message is best displayed in an HTML viewer. "
            + ("Standard confidentiality footer text. " * 10)
        )
        raw = (
            "From: Privacy <privacy@broker.example>\n"
            "To: morgan@example.com\n"
            "Subject: Update\n"
            "MIME-Version: 1.0\n"
            "Content-Type: multipart/alternative; boundary=B1\n\n"
            f"--B1\nContent-Type: text/plain; charset=utf-8\n\n{long_boilerplate}\n"
            "--B1\nContent-Type: text/html; charset=utf-8\n\n"
            "<p>Your profile has been removed.</p>\n--B1--\n"
        ).encode("utf-8")
        text, _dom = ryd_reply.parse_eml(raw)
        self.assertEqual(ryd_reply.classify(text)["reply_class"], "removed")

    def test_open_filed_closes_leftover_and_stale_clocks_on_refile(self) -> None:
        pid = self.seed_primary()
        with self.connect() as con:
            bid = ryd.broker_id_for(con, "AlphaBroker")
            lid = ryd.add_listing(con, pid, "AlphaBroker", "https://alpha.example/u/1")
            con.execute(
                "INSERT INTO leftover (listing_id, why, next_step, open, updated_at_utc) "
                "VALUES (?, 'still live', 'refile', 1, '2026-09-01T00:00:00Z')",
                (lid,),
            )
            for kind in ("verify_email", "relist_90d"):
                con.execute(
                    "INSERT INTO clock (person_id, listing_id, broker_id, kind, legal_basis, started_at_utc, due_at_utc, status) "
                    "VALUES (?, ?, ?, ?, 'test', '2026-09-01T00:00:00Z', '2026-09-10T00:00:00Z', 'open')",
                    (pid, lid, bid, kind),
                )
            con.execute(
                "INSERT INTO clock (person_id, listing_id, broker_id, kind, legal_basis, started_at_utc, due_at_utc, status) "
                "VALUES (?, NULL, ?, 'legal_response', 'old', '2026-09-01T00:00:00Z', '2026-10-15T00:00:00Z', 'open')",
                (pid, bid),
            )
            ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, received_on="2026-10-01",
                today=date(2026, 10, 1), bind_sole_listing=True,
            )
            ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, received_on="2026-10-05",
                today=date(2026, 10, 5), bind_sole_listing=True,
            )
            open_left = con.execute("SELECT COUNT(*) FROM leftover WHERE listing_id = ? AND open = 1", (lid,)).fetchone()[0]
            stale = con.execute(
                "SELECT COUNT(*) FROM clock WHERE person_id = ? AND broker_id = ? "
                "AND kind IN ('verify_email', 'relist_90d') AND status = 'open'",
                (pid, bid),
            ).fetchone()[0]
            self.assertEqual(open_left, 0)
            self.assertEqual(stale, 0)

    def test_interim_recheck_present_does_not_block_overdue_draft(self) -> None:
        pid = self.seed_primary(region="CO")
        with self.connect() as con:
            bid = ryd.broker_id_for(con, "SlowBroker")
            lid = ryd.add_listing(con, pid, "SlowBroker", "https://slow.example/p/1")
            opened = ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, listing_id=lid,
                received_on="2026-10-01", today=date(2026, 10, 1),
            )
            ryd_reply.recheck(
                con, case_id=opened["case_id"], outcome="present", today=date(2026, 10, 15),
            )
            nxt = ryd_reply.prepare_next(con, today=date(2026, 11, 20), person_id=pid)
            self.assertEqual(nxt["counts"]["overdue"], 1)
            self.assertEqual(nxt["items"][0]["draft_kind"], "follow_up")

    def test_recheck_present_after_gone_closes_relist_90d_clock(self) -> None:
        pid = self.seed_primary()
        with self.connect() as con:
            bid = ryd.broker_id_for(con, "RelistBroker")
            lid = ryd.add_listing(con, pid, "RelistBroker", "https://relist.example/p/1")
            opened = ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, listing_id=lid,
                received_on="2026-10-01", today=date(2026, 10, 1),
            )
            ryd_reply.recheck(con, case_id=opened["case_id"], outcome="missing", today=date(2026, 10, 10))
            open_relist = con.execute(
                "SELECT COUNT(*) FROM clock WHERE listing_id = ? AND kind = 'relist_90d' AND status = 'open'", (lid,)
            ).fetchone()[0]
            self.assertEqual(open_relist, 1)
            ryd_reply.recheck(con, case_id=opened["case_id"], outcome="present", today=date(2026, 11, 10))
            still_open = con.execute(
                "SELECT COUNT(*) FROM clock WHERE listing_id = ? AND kind = 'relist_90d' AND status = 'open'", (lid,)
            ).fetchone()[0]
            self.assertEqual(still_open, 0)

    def test_direct_reply_binds_sole_listing(self) -> None:
        pid = self.seed_primary()
        with self.connect() as con:
            bid = ryd.broker_id_for(con, "DirectBroker")
            lid = ryd.add_listing(con, pid, "DirectBroker", "https://direct.example/p/1")
            res = ryd_reply.record_reply(
                con, workspace=self.ws, person_id=pid, broker_id=bid,
                text="We have received your request and are processing it.",
                today=date(2026, 10, 5), bind_sole_listing=True,
            )
            case = con.execute("SELECT listing_id FROM broker_case WHERE id = ?", (res["case_id"],)).fetchone()
            lst = con.execute("SELECT status FROM listing WHERE id = ?", (lid,)).fetchone()
            self.assertEqual(case[0], lid)
            self.assertEqual(lst[0], "filed")


class ValidationAndRosterHardeningTests(WarRoomBase):
    def test_update_person_clears_stale_us_region_and_revokes_guardian(self) -> None:
        pid = self.seed_primary(country="US", region="CA")
        with self.connect() as con:
            ryd.update_person(con, pid, country="GB")
            row = con.execute("SELECT residency_country, residency_region FROM person WHERE id = ?", (pid,)).fetchone()
            self.assertEqual((row["residency_country"], row["residency_region"]), ("GB", None))

            cid = ryd.add_family_member(
                con, {"legal_name": "Kid Sample", "relationship": "child", "consent_basis": "parent_of_minor"},
            )
            ryd.record_filer(con, cid, mode="guardian", inbox="morgan.sample@example.com")
            ryd.add_identifier(con, cid, "email", "kid.sample@example.com")
            ryd.update_person(con, cid, consent="authorized_agent")
            active_auth = con.execute(
                "SELECT COUNT(*) FROM filing_authority WHERE person_id = ? AND revoked_at_utc IS NULL", (cid,)
            ).fetchone()[0]
            self.assertEqual(active_auth, 0)

    def test_delete_ident_keeps_guardian_backed_minor_complete(self) -> None:
        self.seed_primary()
        with self.connect() as con:
            cid = ryd.add_family_member(
                con, {"legal_name": "Minor Sample", "relationship": "child", "consent_basis": "parent_of_minor"},
            )
            ryd.record_filer(con, cid, mode="guardian", inbox="morgan.sample@example.com")
            ryd.add_identifier(con, cid, "email", "temp.minor@example.com")
            iid = con.execute(
                "SELECT id FROM identifier WHERE person_id = ? AND kind = 'email'", (cid,)
            ).fetchone()[0]
            ryd.apply_roster_post(con, {"action": "delete_ident", "ident_id": str(iid), "person_id": str(cid)})
            ic = con.execute("SELECT intake_complete FROM person WHERE id = ?", (cid,)).fetchone()[0]
            self.assertEqual(ic, 1)

    def test_record_filer_inbox_rejects_invalid_email_and_crlf(self) -> None:
        self.seed_primary()
        with self.connect() as con:
            cid = ryd.add_family_member(
                con, {"legal_name": "Child Sample", "relationship": "child", "consent_basis": "parent_of_minor"},
            )
            for bad in ("not-an-email", "ok@example.com\nBcc: evil@example.com", "bad\r@example.com"):
                with self.assertRaises(ValueError):
                    ryd.record_filer(con, cid, mode="guardian", inbox=bad)

    def test_future_dates_and_non_us_attestation_refused(self) -> None:
        pid = self.seed_primary()
        with self.connect() as con:
            with self.assertRaises(ValueError):
                ryd.record_attestation(con, pid, "CO", attested_on="2099-01-01")
            bid = ryd.broker_id_for(con, "TimeBroker")
            opened = ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, received_on="2026-10-01", today=date(2026, 10, 1),
            )
            gb_id = ryd.add_family_member(
                con,
                {"legal_name": "Pat Brit", "relationship": "parent", "consent_basis": "authorized_agent",
                 "residency_country": "GB", "residency_region": "ENG"},
            )
            with self.assertRaises(ValueError):
                ryd.record_attestation(con, gb_id, "CO", attested_on="2026-10-01")
        # CLI `recheck --on` must refuse future dates
        rc = ryd.main(["recheck", "--workspace", str(self.ws), "--case-id", str(opened["case_id"]),
                       "--outcome", "missing", "--on", "2099-01-01"])
        self.assertNotEqual(rc, 0)

    def test_name_length_and_newline_validation_consistent(self) -> None:
        too_long = "A" * 129
        with_nl = "First\nLast"
        with self.connect() as con:
            for bad in (too_long, with_nl):
                with self.assertRaises(ValueError):
                    ryd.add_primary_person(con, bad, country="US", region="GA")
            pid = ryd.add_primary_person(con, "Valid Primary", country="US", region="GA")
            for bad in (too_long, with_nl):
                with self.assertRaises(ValueError):
                    ryd.add_family_member(
                        con, {"legal_name": bad, "relationship": "spouse", "consent_basis": "authorized_agent"},
                    )
                with self.assertRaises(ValueError):
                    ryd.update_person(con, pid, name=bad)


class PrivacyReportAndThemeTests(WarRoomBase):
    def test_pii_and_drop_id_scrubbed_in_recap_report_and_next(self) -> None:
        pid = self.seed_primary(name="Evelyn Vance", country="US", region="CA")
        with self.connect() as con:
            ryd.add_identifier(con, pid, "address", "742 Evergreen Terrace, Sacramento, CA 95814")
            poison = "ShadyBroker DROP-84729103 Evelyn Vance 742 Evergreen Terrace"
            bid = ryd.broker_id_for(con, poison)
            lid = ryd.add_listing(con, pid, poison, "https://shady.example/p/1")
            ryd_reply.open_filed(
                con, person_id=pid, broker_id=bid, listing_id=lid,
                received_on="2026-10-01", today=date(2026, 10, 1),
            )
            nxt_text = ryd_reply.format_queue(ryd_reply.build_queue(con, today=date(2026, 10, 5)))
        now = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)
        data = ryd.report_from_db(self.db, pid)
        m = ryd_report.card_model(data, now=now)
        recap = ryd_report.render_recap(data, m, now=now)
        md = ryd_report.render_md(m)
        txt = ryd_report.render_text(m)
        js = ryd_report.render_json(m)
        for blob in (recap, md, txt, js):
            for secret in ("DROP-84729103", "Evelyn Vance", "742 Evergreen Terrace"):
                self.assertNotIn(secret, blob)
        self.assertNotIn("DROP-84729103", nxt_text)

    def test_malformed_broker_case_dates_do_not_crash_recap_or_next(self) -> None:
        pid = self.seed_primary()
        with self.connect() as con:
            bid = ryd.broker_id_for(con, "WeirdDateBroker")
            con.execute(
                "INSERT INTO broker_case (person_id, broker_id, status, received_on, wait_anchor, due_on, recheck_due_on, "
                "created_at_utc, updated_at_utc) VALUES (?, ?, 'waiting', 'not-a-date', 'bad', '2026-99-99', 'nope', "
                "'2026-10-01T00:00:00Z', '2026-10-01T00:00:00Z')",
                (pid, bid),
            )
            q = ryd_reply.build_queue(con, today=date(2026, 10, 5))
        now = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)
        data = ryd.report_from_db(self.db, pid)
        m = ryd_report.card_model(data, now=now)
        recap = ryd_report.render_recap(data, m, now=now)
        self.assertIn("RECAP", recap)
        self.assertEqual(len(q["items"]), 1)

    def test_twelve_person_recap_bounded_and_sorts_urgent_first(self) -> None:
        self.seed_primary(name="Primary Member", country="US", region="GA")
        with self.connect() as con:
            for idx in range(2, 13):
                region = "CA" if idx == 12 else "GA"
                mid = ryd.add_family_member(
                    con,
                    {"legal_name": f"Member {idx}", "relationship": "other",
                     "consent_basis": "authorized_agent", "residency_country": "US", "residency_region": region},
                )
                ryd.add_identifier(con, mid, "email", f"m{idx}@example.com")
        now = datetime(2026, 10, 5, 12, 0, tzinfo=timezone.utc)
        data = ryd.report_from_db(self.db, 1)
        m = ryd_report.card_model(data, now=now)
        recap = ryd_report.render_recap(data, m, now=now)
        lines = recap.splitlines()
        self.assertLessEqual(len(lines), 30, f"recap too tall ({len(lines)} lines):\n{recap}")
        other_lines = [ln for ln in lines if ln.strip().startswith("#")]
        self.assertTrue(other_lines)
        self.assertIn("#12", other_lines[0])
        self.assertIn("CA DROP pending", other_lines[0])

    def test_light_and_dark_png_status_rgb_meet_wcag_aa(self) -> None:
        light_panel = ryd_report.THEMES["light"]["panel"]
        for status, rgb in ryd_report.STATUS_RGB.items():
            ratio = _contrast(rgb, light_panel)
            self.assertGreaterEqual(ratio, 4.5, f"Light PNG status {status} contrast {ratio:.2f} < 4.5")
        dark_panel = ryd_report.THEMES["dark"]["panel"]
        for status, rgb in ryd_report.STATUS_RGB_BY_THEME["dark"].items():
            ratio = _contrast(rgb, dark_panel)
            self.assertGreaterEqual(ratio, 4.5, f"Dark PNG status {status} contrast {ratio:.2f} < 4.5")

    def test_dashboard_uses_responsive_table_wrap(self) -> None:
        self.seed_primary()
        with self.connect() as con:
            bid = ryd.broker_id_for(con, "Spokeo")
            lid = ryd.add_listing(con, 1, "Spokeo", "https://www.spokeo.com/Jane-Sample")
            ryd_reply.open_filed(
                con, person_id=1, broker_id=bid, listing_id=lid,
                received_on="2026-10-01", today=date(2026, 10, 1),
            )
        data = ryd.report_from_db(self.db, 1)
        html_doc = ryd.render_html(data, live=True)
        self.assertIn('class="table-wrap"', html_doc)
        css = (SCRIPTS / "dashboard.css").read_text(encoding="utf-8")
        self.assertIn(".table-wrap", css)
        self.assertIn("overflow-x: auto", css)


if __name__ == "__main__":
    unittest.main()
