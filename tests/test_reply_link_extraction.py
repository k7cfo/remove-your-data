# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Link guard bypasses: backslash userinfo, upper-case schemes, Markdown links."""
from __future__ import annotations

import sys
import unittest

import test_ryd as support

sys.path.insert(0, str(support.REPO / "scripts"))
import ryd_reply  # noqa: E402

ALLOWED = ["https://broker.com/optout"]


class LinkGuardBypassTests(unittest.TestCase):
    def test_backslash_userinfo_uses_browser_host(self) -> None:
        for url in ("https://evil.com\\@broker.com/x", "https://evil.com\\\\@broker.com/x"):
            row = ryd_reply.check_links(url, ALLOWED)[0]
            self.assertEqual(row["host"], "evil.com", url)
            self.assertFalse(row["ok_to_open"], url)

    def test_upper_case_schemes_are_extracted(self) -> None:
        urls = ryd_reply.extract_urls("HTTPS://EVIL.COM/x  Https://evil.com/y")
        self.assertEqual(urls, ["HTTPS://EVIL.COM/x", "Https://evil.com/y"])
        rows = ryd_reply.check_links("HTTPS://EVIL.COM/x", ALLOWED)
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["ok_to_open"])

    def test_markdown_link_splits_into_two_urls(self) -> None:
        rows = ryd_reply.check_links("[https://broker.com/a](https://evil.com/b)", ["https://broker.com"])
        self.assertEqual([r["host"] for r in rows], ["broker.com", "evil.com"])
        self.assertEqual([r["ok_to_open"] for r in rows], [True, False])

    def test_ipv6_literal_links_are_extracted(self) -> None:
        urls = ryd_reply.extract_urls("verify https://[2001:db8::1]/x")
        self.assertEqual(urls, ["https://[2001:db8::1]/x"])


if __name__ == "__main__":
    unittest.main()
