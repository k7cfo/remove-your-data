# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Reply email parsing: HTML links, entities, stub plain part, bad charset, empty message."""
from __future__ import annotations

import tempfile
import time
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


class HrefWhitespaceTests(unittest.TestCase):
    """Browsers drop tab, CR and LF inside a URL, so the guard must judge the URL they would open."""

    def rows_for(self, href: str) -> list:
        raw = eml(f'<p>Please verify your email.</p><a href="{href}">Verify</a>', "text/html; charset=utf-8")
        text, _domain = ryd_reply.parse_eml(raw)
        return ryd_reply.check_links(text, ["https://www.spokeo.com/optout"])

    def test_tab_entity_before_at_sign_is_judged_as_the_real_host(self) -> None:
        rows = self.rows_for("https://www.spokeo.com&#9;@evil.example/verify?t=1")
        self.assertTrue(rows)
        self.assertEqual([r["host"] for r in rows], ["evil.example"])
        self.assertFalse(any(r["ok_to_open"] for r in rows))

    def test_newline_entity_inside_host_is_judged_as_the_real_host(self) -> None:
        rows = self.rows_for("https://www.spokeo.com&#10;.evil.example/v2")
        self.assertTrue(rows)
        self.assertFalse(any(r["ok_to_open"] for r in rows))
        self.assertTrue(all(ryd_reply.registrable(r["host"]) == "evil.example" for r in rows), rows)

    def test_carriage_return_entity_is_stripped_too(self) -> None:
        rows = self.rows_for("https://www.spokeo.com&#13;@evil.example/v3")
        self.assertEqual([r["host"] for r in rows], ["evil.example"])
        self.assertFalse(any(r["ok_to_open"] for r in rows))

    def test_plain_broker_href_is_still_ok(self) -> None:
        rows = self.rows_for("https://www.spokeo.com/verify?t=1&amp;u=2")
        self.assertEqual([r["host"] for r in rows], ["spokeo.com"])
        self.assertTrue(rows[0]["ok_to_open"])


class HtmlParsingIsLinearTests(unittest.TestCase):
    """Hostile HTML must not take quadratic time (the file cap is 2 MB)."""

    def assert_fast(self, markup: str) -> None:
        started = time.perf_counter()
        ryd_reply._html_to_text(markup)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 0.5, f"{len(markup)} chars took {elapsed:.2f}s")

    def test_many_open_brackets(self) -> None:
        self.assert_fast("<" * (160 * 1024))

    def test_many_unclosed_style_tags(self) -> None:
        self.assert_fast("<style>" * (56 * 1024 // 7))

    def test_many_unclosed_comments(self) -> None:
        self.assert_fast("<!--" * (32 * 1024 // 4))

    def test_unclosed_comment_script_and_style_hide_to_the_end(self) -> None:
        for opener in ("<!-- ", "<script>", "<STYLE type='text/css'>"):
            with self.subTest(opener=opener):
                text, links = ryd_reply._html_to_text(
                    f'<p>We have received your request.</p>{opener}<a href="https://evil.example/x">x</a> tail'
                )
                self.assertIn("We have received your request.", text)
                self.assertNotIn("tail", text)
                self.assertEqual(links, [])

    def test_closed_blocks_are_removed_and_text_after_them_stays(self) -> None:
        text, links = ryd_reply._html_to_text(
            '<!-- <a href="https://evil.example/c">c</a> --><Script type="x">var a = "<a href=https://evil.example/s>";'
            '</script ><style>p{}</style>after <a href="https://www.example.com/ok">ok</a><styles>kept</styles>'
        )
        self.assertEqual(links, ["https://www.example.com/ok"])
        self.assertIn("after", text)
        self.assertIn("kept", text)
        self.assertNotIn("var a", text)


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
