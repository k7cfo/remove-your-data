# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Link text taken from a hostile reply is printable and bounded. Synthetic data only."""
from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import test_ryd as support  # noqa: E402
import ryd_reply  # noqa: E402

ryd = support.ryd
HOSTILE = (
    "verify your request at https://exa\x1b[31mmple.com/\x1b]8;;http://evil.test\x07x "
    "or https://bidi‮example.com/a and https://zero​width.example/ "
    "and https://long.example/" + "a" * 10000 + "\n"
)


def printable_or_newline(text: str) -> bool:
    return all(ch == "\n" or ch.isprintable() for ch in text)


class LinkTextTests(unittest.TestCase):
    def test_extract_urls_stops_at_control_and_bidi(self) -> None:
        urls = ryd_reply.extract_urls(HOSTILE)
        self.assertTrue(urls)
        for url in urls:
            self.assertTrue(printable_or_newline(url), repr(url))
            self.assertLessEqual(len(url), 2010)
            self.assertNotIn("‮", url)
            self.assertNotIn("​", url)

    def test_check_links_rows_are_printable_and_bounded(self) -> None:
        for row in ryd_reply.check_links(HOSTILE, ["https://example.com/optout"]):
            # The url keeps up to URL_RE's 2000-character cap (a verify token must stay whole);
            # host is still short. Non-printables are stripped either way.
            for key, bound in (("url", 2000), ("host", 200)):
                self.assertTrue(printable_or_newline(row[key]), repr(row[key]))
                self.assertLessEqual(len(row[key]), bound)
            self.assertIn("truncated", row)

    def test_long_verify_token_link_comes_back_whole(self) -> None:
        token = "t" * 300
        url = f"https://www.example.com/verify?token={token}"
        rows = ryd_reply.check_links(f"Confirm here: {url}", ["https://example.com/optout"])
        self.assertEqual(rows[0]["url"], url)
        self.assertIs(rows[0]["truncated"], False)
        self.assertTrue(rows[0]["ok_to_open"])
        out = {"reply_class": "verify_link", "also_matched": []}
        self.assertTrue(any("example.com" in line for line in ryd_reply.guidance_for(out, rows)))

    def test_cut_link_is_never_ok_to_open(self) -> None:
        # URL_RE stops at 2000 characters; the real host (after '@') lies past the cut.
        hostile = "https://spokeo.com:x" + "a" * 2100 + "@evil.example/confirm"
        rows = ryd_reply.check_links(hostile, ["https://www.spokeo.com/optout"])
        self.assertEqual(len(rows), 1)
        self.assertIs(rows[0]["truncated"], True)
        self.assertIs(rows[0]["ok_to_open"], False)
        self.assertEqual(rows[0]["reason"], "link too long to check; do not open")
        self.assertNotEqual(rows[0]["host"], "spokeo.com")

    def test_cut_link_ending_in_stripped_punctuation_is_never_ok_to_open(self) -> None:
        # The cut lands in a run of ')' that extract_urls strips, so the kept url is short.
        hostile = "https://spokeo.com:x" + ")" * 2100 + "@evil.example/confirm"
        rows = ryd_reply.check_links(hostile, ["https://www.spokeo.com/optout"])
        self.assertEqual(len(rows), 1)
        self.assertIs(rows[0]["truncated"], True)
        self.assertIs(rows[0]["ok_to_open"], False)
        self.assertEqual(rows[0]["reason"], "link too long to check; do not open")

    def test_unparsed_host_fallback_is_safe(self) -> None:
        rows = ryd_reply.check_links("see https://[bad\x1b[31m/x", [])
        out = {"reply_class": "verify_link", "also_matched": []}
        for line in ryd_reply.guidance_for(out, rows):
            self.assertTrue(printable_or_newline(line), repr(line))

    def test_display_safe(self) -> None:
        self.assertEqual(ryd_reply.display_safe("a\x1b[31m\nb‮c"), "a [31m b c")
        self.assertEqual(len(ryd_reply.display_safe("x" * 500)), 80)
        self.assertEqual(ryd_reply.display_safe(None), "")

    def test_normal_urls_unchanged(self) -> None:
        text = "Open https://www.example.com/optout?id=7&x=y now."
        self.assertEqual(ryd_reply.extract_urls(text), ["https://www.example.com/optout?id=7&x=y"])
        rows = ryd_reply.check_links(text, ["https://example.com/optout"])
        self.assertEqual(rows[0]["url"], "https://www.example.com/optout?id=7&x=y")
        self.assertEqual(rows[0]["host"], "example.com")
        self.assertTrue(rows[0]["ok_to_open"])


class FormatReplyTests(support.WorkspaceCase):
    def test_format_reply_has_no_raw_escape_and_short_lines(self) -> None:
        with ryd.connect(self.db, readonly=False) as con:
            pid = support.add_primary(con)
            bid = ryd.broker_id_for(con, "Example Broker")
            con.execute("UPDATE broker SET optout_url = ? WHERE id = ?", ("https://example.com/optout", bid))
            con.commit()
            out = ryd_reply.record_reply(
                con, workspace=self.workspace, person_id=pid, broker_id=bid,
                text=HOSTILE, today=date(2026, 3, 1),
            )
            con.commit()
        shown = ryd_reply.format_reply(out)
        self.assertTrue(printable_or_newline(shown), repr(shown))
        self.assertLess(max(len(line) for line in shown.splitlines()), 260)
        for row in out["links"]:
            self.assertTrue(printable_or_newline(row["url"] + row["host"]))


if __name__ == "__main__":
    unittest.main()
