# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Reply classifier false results: acknowledgement boilerplate, negation scope, refusals, quoted text."""
from __future__ import annotations

import unittest

from test_reply import FIXTURES  # also puts scripts/ on sys.path

import ryd_reply  # noqa: E402


def cls(text: str) -> str:
    return ryd_reply.classify(text)["reply_class"]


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


if __name__ == "__main__":
    unittest.main()
