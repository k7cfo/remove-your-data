# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Reply email parsing: HTML links, entities, stub plain part, bad charset, empty message."""
from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from test_reply import ryd  # also puts scripts/ on sys.path

import ryd_reply  # noqa: E402

HEAD = (
    "From: Support <support@example.com>\n"
    "To: sam.example@example.com\n"
    "Subject: Your request\n"
    "MIME-Version: 1.0\n"
)


def eml(body: str, ctype: str = "text/plain; charset=utf-8") -> bytes:
    return (HEAD + f"Content-Type: {ctype}\n\n" + body).encode("utf-8")


class HtmlParsingTests(unittest.TestCase):
    def test_html_only_verification_mail_keeps_its_link(self) -> None:
        raw = eml(
            '<html><body><p>Please verify your email.</p>'
            '<a href="https://www.example.com/optout/confirm?a=1&amp;b=2">Confirm</a></body></html>',
            "text/html; charset=utf-8",
        )
        text, _domain = ryd_reply.parse_eml(raw)
        self.assertIn("https://www.example.com/optout/confirm?a=1&b=2", ryd_reply.extract_urls(text))
        rows = ryd_reply.check_links(text, ["https://example.com/optout"])
        self.assertTrue(rows)
        self.assertTrue(rows[0]["ok_to_open"])

    def test_a_link_inside_a_comment_is_not_extracted(self) -> None:
        raw = eml(
            '<p>We have received your request.</p><!-- <a href="https://evil.example.net/x">hidden</a> -->'
            '<a href="https://www.example.com/ok">ok</a>',
            "text/html; charset=utf-8",
        )
        text, _domain = ryd_reply.parse_eml(raw)
        self.assertNotIn("evil.example.net", text)
        self.assertIn("https://www.example.com/ok", text)

    def test_entities_are_decoded_and_style_script_are_dropped(self) -> None:
        raw = eml(
            "<style>.removed { color: red }</style><script>var x = 'has been removed';</script>"
            "<p>We&nbsp;have&nbsp;received your request.&#39;s &amp; done</p>",
            "text/html; charset=utf-8",
        )
        text, _domain = ryd_reply.parse_eml(raw)
        self.assertNotIn("&nbsp;", text)
        self.assertNotIn("&amp;", text)
        self.assertNotIn("color: red", text)
        self.assertNotIn("var x", text)
        self.assertIn("'s & done", text)
        self.assertEqual(ryd_reply.classify(text)["reply_class"], "acknowledged")

    def test_stub_plain_part_does_not_hide_the_html_answer(self) -> None:
        raw = (
            HEAD + "Content-Type: multipart/alternative; boundary=BND\n\n"
            "--BND\nContent-Type: text/plain; charset=utf-8\n\n"
            "Please view this email in an HTML capable client.\n"
            "--BND\nContent-Type: text/html; charset=utf-8\n\n"
            "<p>Your profile has been removed.</p>\n"
            "--BND--\n"
        ).encode("utf-8")
        text, _domain = ryd_reply.parse_eml(raw)
        self.assertEqual(ryd_reply.classify(text)["reply_class"], "removed")

    def test_real_plain_part_still_wins(self) -> None:
        long_plain = "We have received your request. " + ("Reference text. " * 20)
        raw = (
            HEAD + "Content-Type: multipart/alternative; boundary=BND\n\n"
            f"--BND\nContent-Type: text/plain; charset=utf-8\n\n{long_plain}\n"
            "--BND\nContent-Type: text/html; charset=utf-8\n\n"
            "<p>Your profile has been removed.</p>\n--BND--\n"
        ).encode("utf-8")
        text, _domain = ryd_reply.parse_eml(raw)
        self.assertEqual(ryd_reply.classify(text)["reply_class"], "acknowledged")

    def test_unknown_charset_decodes_the_payload_only(self) -> None:
        raw = eml("Your profile has been removed.", "text/plain; charset=foo-bar")
        text, domain = ryd_reply.parse_eml(raw)
        self.assertEqual(domain, "example.com")
        self.assertIn("Your profile has been removed.", text)
        self.assertNotIn("sam.example@example.com", text)
        self.assertNotIn("MIME-Version", text)
        multi = (
            HEAD + "Content-Type: multipart/mixed; boundary=BND\n\n"
            "--BND\nContent-Type: text/plain; charset=foo-bar\n\nWe have removed your listing.\n--BND--\n"
        ).encode("utf-8")
        self.assertIn("We have removed your listing.", ryd_reply.parse_eml(multi)[0])


class EmptyMessageTests(unittest.TestCase):
    def test_body_less_message_is_rejected_by_record_reply(self) -> None:
        text, _domain = ryd_reply.parse_eml(eml(""))
        self.assertEqual(text.strip(), "")
        no_subject = (b"From: a@example.com\nTo: b@example.com\nContent-Type: text/plain\n\n")
        self.assertEqual(ryd_reply.parse_eml(no_subject)[0], "")
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            db = ryd.init_workspace(ws)
            with ryd.connect(db, readonly=False) as con:
                from test_reply import _broker, _person
                pid, bid = _person(con), _broker(con)
                with self.assertRaises(ValueError) as caught:
                    ryd_reply.record_reply(
                        con, workspace=ws, person_id=pid, broker_id=bid, text=text, today=date(2026, 3, 1),
                    )
            self.assertIn("empty", str(caught.exception))

    def test_bounce_with_only_a_dsn_marker_is_not_empty(self) -> None:
        raw = (
            HEAD + "Content-Type: multipart/report; report-type=delivery-status; boundary=BND\n\n"
            "--BND\nContent-Type: message/delivery-status\n\nStatus: 5.1.1\n--BND--\n"
        ).encode("utf-8")
        text, _domain = ryd_reply.parse_eml(raw)
        self.assertEqual(ryd_reply.classify(text)["reply_class"], "bounced")


if __name__ == "__main__":
    unittest.main()
