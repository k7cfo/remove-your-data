# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Reply classifier false results: acknowledgement boilerplate, negation scope, refusals, quoted text."""
from __future__ import annotations

import unittest

from test_reply import FIXTURES  # also puts scripts/ on sys.path

import ryd_reply  # noqa: E402


def cls(text: str) -> str:
    return ryd_reply.classify(text)["reply_class"]


# One table, run together, so a fix for one phrasing cannot quietly break another.
# Each row: a synthetic broker reply and the class it must get.
REGRESSION_TABLE: tuple[tuple[str, str], ...] = (
    # Boilerplate about deleted data, or a removal that is promised or conditional, is not a claim.
    ("Thank you for contacting us. We have received your deletion request. "
     "Please note that data that is deleted cannot be recovered.", "acknowledged"),
    ("Your data is removed from our marketing lists within 10 business days.", "unknown"),
    ("Your record is deleted only after you confirm via the link we sent.", "unknown"),
    ("We received your request. Data that was deleted cannot be restored.", "acknowledged"),
    ("Your data is deleted once our review is complete.", "unknown"),
    ("Your record is deleted unless you object within 10 days.", "unknown"),
    ("Your listing will be removed within 72 hours.", "unknown"),
    ("Your profile is removed only if you click the confirmation link below.", "verify_link"),
    ("We will notify you once your information has been removed.", "unknown"),
    ("Your listing has not been removed.", "unknown"),
    # Form nouns are asks again, unless the sentence acknowledges a form already sent.
    ("Please complete our online opt-out form at https://example.com/optout.", "use_form"),
    ("Opt-out requests must be submitted through our web form.", "use_form"),
    ("Requests sent by email are not accepted; use the online form.", "use_form"),
    ("We do not take removal requests by email. Please use our opt-out form.", "use_form"),
    ("Please submit the web form on our site.", "use_form"),
    ("Please fill out the form at https://example.com/privacy.", "use_form"),
    ("Please visit our opt-out form to continue.", "use_form"),
    ("We have received your online form submission. Reference number 123.", "acknowledged"),
    ("We have received your web form submission. For more details see our FAQ.", "acknowledged"),
    ("Thank you for submitting your request through our web form. Your ticket number is 4471.", "acknowledged"),
    ("We have received your opt-out request and it is being processed. "
     "For more information see our privacy policy.", "acknowledged"),
    # Clear removal claims.
    ("Your listing has been removed from our site.", "removed"),
    ("Your listing was removed.", "removed"),
    ("Your listing is removed.", "removed"),
    ("Your profile is removed and will no longer appear in search results.", "removed"),
    ("We have taken down your listing.", "removed"),
    ("Your data was deleted successfully.", "removed"),
    ("Your information has been deleted. Thank you.", "removed"),
    ("After reviewing your request, we have removed your listing.", "removed"),
    ("Your profile has been removed from our site. Your data has not been sold.", "removed"),
    ("On Mon, Jan 5 2026, Broker <a@b.example> wrote:\n> quoted text\n\nYour listing has been removed.", "removed"),
    # The other classes.
    ("Your request has been received and is under review.", "acknowledged"),
    ("We are reviewing your request and will respond within 45 days.", "acknowledged"),
    ("We are unable to delete the information you asked about. Your request is denied.", "refused"),
    ("We are not able to remove your listing.", "refused"),
    ("We will not remove your record.", "refused"),
    ("There is no record of that name.", "no_record"),
    ("We were unable to locate a listing for this name.", "no_record"),
    ("We cannot process your request without a copy of your government-issued ID.", "needs_id"),
    ("We are unable to proceed without a copy of your driver's license.", "needs_id"),
    ("Please send a copy of your passport.", "needs_id"),
    ("Please do not send a copy of your passport.", "unknown"),
    ("Click this link to verify your email and confirm your opt-out.", "verify_link"),
    ("Enter the verification code we sent to finish.", "verify_link"),
    ("We need more information to find the right profile.", "needs_more_info"),
    ("Could you send more details about which profile?", "needs_more_info"),
    ("Your message was not delivered. This is a permanent error.", "bounced"),
    ("Thanks for the note about the weather.", "unknown"),
    ("This call has no recording.", "unknown"),
)


class RegressionTableTests(unittest.TestCase):
    def test_every_row_together(self) -> None:
        wrong = [(text, want, cls(text)) for text, want in REGRESSION_TABLE if cls(text) != want]
        self.assertEqual(wrong, [])
        self.assertGreaterEqual(len(REGRESSION_TABLE), 45)

    def test_non_claims_keep_their_follow_up(self) -> None:
        # A false removal claim would drop the statutory follow-up for a recheck.
        for text in (
            "Thank you for contacting us. We have received your deletion request. "
            "Please note that data that is deleted cannot be recovered.",
            "Your data is removed from our marketing lists within 10 business days.",
            "Your record is deleted only after you confirm via the link we sent.",
        ):
            got = ryd_reply.classify(text)
            self.assertNotEqual(ryd_reply.status_for(got), "claimed_removed", text)


class AcknowledgementBoilerplateTests(unittest.TestCase):
    def test_boilerplate_does_not_hijack_an_acknowledgement(self) -> None:
        for text in (
            "We have received your opt-out request and it is being processed. "
            "For more information see our privacy policy.",
            "We have received your online form submission. Reference number 123.",
            "We have received your web form submission. For more details see our FAQ.",
        ):
            got = ryd_reply.classify(text)
            self.assertEqual(got["reply_class"], "acknowledged", text)
            self.assertEqual(ryd_reply.status_for(got), "waiting", text)

    def test_imperative_requests_still_classify(self) -> None:
        self.assertEqual(cls("We need more information to find the right profile."), "needs_more_info")
        self.assertEqual(cls("Please provide the city shown on the listing."), "needs_more_info")
        self.assertEqual(cls("Please use our online form to opt out."), "use_form")
        self.assertEqual(cls("Please submit the web form on our site."), "use_form")
        self.assertEqual(cls("Please use our opt-out form."), "use_form")


class NegationScopeTests(unittest.TestCase):
    def test_unrelated_negation_in_another_sentence_does_not_block_a_removal(self) -> None:
        got = ryd_reply.classify("Your profile has been removed from our site. Your data has not been sold.")
        self.assertEqual(got["reply_class"], "removed")
        self.assertEqual(ryd_reply.status_for(got), "claimed_removed")

    def test_future_or_conditional_removal_is_not_removed(self) -> None:
        for text in (
            "We will notify you once your information has been removed.",
            "If your profile has been removed, no further action is needed.",
            "You will hear from us when your listing has been removed.",
        ):
            self.assertNotEqual(cls(text), "removed", text)

    def test_same_sentence_negation_still_blocks(self) -> None:
        self.assertNotEqual(cls("Your listing has not been removed."), "removed")
        self.assertNotEqual(cls("Your listing could not be removed, so it has been removed from nothing."), "removed")

    def test_refusals_in_plain_words(self) -> None:
        for text in (
            "We are not able to remove your listing.",
            "We will not remove your record.",
            "We were unable to remove it.",
        ):
            got = ryd_reply.classify(text)
            self.assertEqual(got["reply_class"], "refused", text)
            self.assertEqual(ryd_reply.status_for(got), "needs_you", text)

    def test_past_and_passive_removals(self) -> None:
        for text in (
            "Your listing was removed.",
            "Your listing is removed.",
            "We have taken down your listing.",
            "Your data was deleted successfully",
        ):
            got = ryd_reply.classify(text)
            self.assertEqual(got["reply_class"], "removed", text)
            self.assertEqual(ryd_reply.status_for(got), "claimed_removed", text)


class PriorityAndQuotedTextTests(unittest.TestCase):
    def test_a_policy_sentence_does_not_ask_for_id(self) -> None:
        got = ryd_reply.classify("Your profile has been removed. We never ask for your Social Security number.")
        self.assertEqual(got["reply_class"], "removed")
        self.assertEqual(ryd_reply.status_for(got), "claimed_removed")
        self.assertNotEqual(cls("Please do not send a copy of your passport."), "needs_id")
        self.assertEqual(cls("Please send a copy of your passport."), "needs_id")

    def test_removed_wins_status_over_id_and_no_record_words(self) -> None:
        for text in (
            "Your profile has been removed. Please send your driver's license if you want a receipt.",
            "Your profile has been removed. We now hold no record of you.",
        ):
            got = ryd_reply.classify(text)
            self.assertIn("removed", {got["reply_class"]} | {r["reply_class"] for r in got["also_matched"]})
            self.assertEqual(ryd_reply.status_for(got), "claimed_removed", text)

    def test_words_must_match_whole(self) -> None:
        self.assertEqual(cls("This call has no recording."), "unknown")
        self.assertEqual(cls("There is no record of that name."), "no_record")

    def test_quoted_original_is_not_classified(self) -> None:
        angle = "Thanks for the note about the weather.\n\n> Please remove my listing. I have no record of a reply.\n> We have removed your listing\n"
        self.assertEqual(cls(angle), "unknown")
        wrote = (
            "Thanks for the note about the weather.\n\n"
            "On Mon, Jan 5, 2026 at 3:00 PM Sam Example <sam.example@example.com> wrote:\n"
            "We have removed your listing.\n"
        )
        self.assertEqual(cls(wrote), "unknown")
        original = "See you soon.\n-----Original Message-----\nFrom: Sam\nYour listing has been removed.\n"
        self.assertEqual(cls(original), "unknown")
        both = "We have received your request.\n\n> your listing has been removed\n"
        self.assertEqual(cls(both), "acknowledged")

    def test_a_message_that_is_all_quote_falls_back_to_the_full_text(self) -> None:
        self.assertEqual(cls("> We have removed your listing."), "removed")

    def test_fixtures_unchanged(self) -> None:
        for name in ("removed", "refused", "no_record", "needs_id", "use_form", "needs_more_info", "acknowledged"):
            text = (FIXTURES / f"{name}.txt").read_text(encoding="utf-8")
            self.assertEqual(cls(text), name)


class RegressionFromTighteningTests(unittest.TestCase):
    def test_clear_claims_are_not_turned_into_unknown(self) -> None:
        for text, want in (
            ("After reviewing your request, we have removed your listing.", "removed"),
            ("We cannot process your request without a copy of your government-issued ID.", "needs_id"),
            ("We are unable to proceed without a copy of your driver's license.", "needs_id"),
            ("Please visit our opt-out form to continue.", "use_form"),
            ("Could you send more details about which profile?", "needs_more_info"),
            ("On Mon, Jan 5 2026, Broker <a@b.example> wrote:\n> quoted text\n\nYour listing has been removed.", "removed"),
        ):
            self.assertEqual(cls(text), want, text)

    def test_top_posted_reply_still_drops_the_quoted_tail(self) -> None:
        text = "Thanks, we will look.\nOn Mon, Jan 5 2026, You <a@b.example> wrote:\nPlease remove my data. It has been removed?"
        self.assertNotEqual(cls(text), "removed")

    def test_removal_in_the_same_sentence_as_an_id_ask_keeps_id_guidance(self) -> None:
        got = ryd_reply.classify("We removed your listing but need a copy of your passport.")
        self.assertEqual(got["reply_class"], "needs_id")
        self.assertEqual(ryd_reply.status_for(got), "needs_you")
        got = ryd_reply.classify("Your listing has been removed. Separately, send a copy of your passport.")
        self.assertEqual(ryd_reply.status_for(got), "claimed_removed")


class AuditClassifierAndQuoteTests(unittest.TestCase):
    def test_crlf_quotes_bottom_posted_eml_html_blockquotes_and_short_plain_html(self) -> None:
        # 1. CRLF quoted replies must still strip the original message.
        crlf = (
            "Thanks for the note.\r\n\r\n"
            "-----Original Message-----\r\n"
            "Your listing has been removed.\r\n"
        )
        self.assertEqual(cls(crlf), "unknown")
        crlf_wrote = (
            "Thanks for the note.\r\n\r\n"
            "On Mon, Jan 5 2026, Sam <sam@example.com> wrote:\r\n"
            "Your listing has been removed.\r\n"
        )
        self.assertEqual(cls(crlf_wrote), "unknown")

        # 2. Bottom-posted .eml reply keeps the broker's reply below Subject: + On...wrote:.
        eml_bottom = (
            b"From: Broker <support@example.com>\n"
            b"Subject: Re: Opt-out\n\n"
            b"On Mon, Jan 5 2026, Sam <sam@example.com> wrote:\n"
            b"> Please delete my record.\n\n"
            b"Your listing has been removed.\n"
        )
        text, _ = ryd_reply.parse_eml(eml_bottom)
        self.assertEqual(cls(text), "removed")

        # 3. HTML <blockquote> quoted thread is stripped while visible reply survives.
        html_quote = (
            b"From: Broker <support@example.com>\n"
            b"Subject: Update\n"
            b"Content-Type: text/html; charset=utf-8\n\n"
            b"<p>We have received your request.</p>"
            b"<div class='gmail_quote'>On Mon, Jan 5, Sam wrote:"
            b"<blockquote>Your listing has been removed.</blockquote></div>"
        )
        text2, _ = ryd_reply.parse_eml(html_quote)
        self.assertEqual(cls(text2), "acknowledged")

        # 4. Short text/plain with quoted marker does not chop off appended HTML body.
        multi = (
            b"From: Broker <support@example.com>\n"
            b"Subject: Update\n"
            b"MIME-Version: 1.0\n"
            b"Content-Type: multipart/alternative; boundary=BND\n\n"
            b"--BND\nContent-Type: text/plain; charset=utf-8\n\n"
            b"See message below.\nOn Mon, Jan 5, Sam wrote:\n> old text\n"
            b"--BND\nContent-Type: text/html; charset=utf-8\n\n"
            b"<p>Your profile has been removed.</p>\n--BND--\n"
        )
        text3, _ = ryd_reply.parse_eml(multi)
        self.assertEqual(cls(text3), "removed")

    def test_high_impact_classifier_edge_cases(self) -> None:
        cases = (
            # Bounce no longer hijacks no_record.
            ("The profile you referenced does not exist in our database.", "no_record"),
            ("550 5.1.1 The email account that you tried to reach does not exist.", "bounced"),
            # Soft refusal disclaimers/redirects do not hijack removed / verify / use_form / needs_more_info.
            ("Your profile has been removed from our site. Please note we cannot remove cached copies from Google.", "removed"),
            ("We cannot remove your listing until you click the confirmation link to verify your email.", "verify_link"),
            ("We cannot delete records via email. Please use our online opt-out form.", "use_form"),
            ("We are unable to remove your profile without more details. Please provide your city.", "needs_more_info"),
            # Real needs_id demands survive earlier unrelated negation and Subject: Do not reply.
            ("We could not verify your identity from your email alone, so please send a government ID.", "needs_id"),
            ("We will not process your request without a photo ID.", "needs_id"),
            ("Subject: Do not reply\nPlease send a government ID to verify your request.", "needs_id"),
            # Real use_form directives survive received/inquiry preamble.
            ("We received your email, however please complete our online opt-out form.", "use_form"),
            ("Subject: We received your inquiry\nPlease use our opt-out form at https://example.com/optout.", "use_form"),
            # Conditional / queue removal false positives blocked.
            ("Before your listing is removed, please verify your email.", "verify_link"),
            ("We received your request. After your profile has been removed, Google may cache it for 30 days.", "acknowledged"),
            ("We received your request. You will receive an email stating your opt-out is complete.", "acknowledged"),
            ("If our privacy compliance team is able to verify the residency claim you submitted, your profile has been removed.", "unknown"),
            ("Your request has been removed from our queue because we need additional information.", "needs_more_info"),
            # Common legitimate removal wording recognized.
            ("We have suppressed your record and opted you out of all listings.", "removed"),
            ("We've removed your profile and your deletion is complete.", "removed"),
        )
        for text, want in cases:
            with self.subTest(want=want, text=text):
                self.assertEqual(cls(text), want)

        # HTML heading + paragraph boundary prevents "If you" in <p> from killing <h1> removal claim.
        html_heading = (
            b"From: Broker <support@example.com>\n"
            b"Subject: Confirmed\n"
            b"Content-Type: text/html; charset=utf-8\n\n"
            b"<h1>Your profile has been removed</h1><p>If you need further help, contact support.</p>"
        )
        htext, _ = ryd_reply.parse_eml(html_heading)
        self.assertEqual(cls(htext), "removed")


if __name__ == "__main__":
    unittest.main()
