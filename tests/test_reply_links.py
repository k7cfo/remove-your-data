# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Link guard: a link passes only on the broker's own host, never a shared two-label root."""
from __future__ import annotations

import unittest

from test_reply import FIXTURES  # also puts scripts/ on sys.path

import ryd_reply  # noqa: E402


def ok(url: str, allowed: list[str]) -> bool:
    return ryd_reply.check_links(url, allowed)[0]["ok_to_open"]


class LinkGuardTests(unittest.TestCase):
    def test_other_site_under_a_shared_suffix_is_refused(self) -> None:
        allowed = ["https://www.broker.co.uk/optout"]
        self.assertFalse(ok("https://evil.co.uk/x", allowed))
        self.assertFalse(ok("https://a.herokuapp.com/x", ["https://b.herokuapp.com/optout"]))
        self.assertFalse(ok("https://other.github.io/x", ["https://broker.github.io/optout"]))

    def test_the_brokers_own_host_and_its_subdomains_pass(self) -> None:
        allowed = ["https://www.broker.co.uk/optout"]
        self.assertTrue(ok("https://broker.co.uk/confirm?t=1", allowed))
        self.assertTrue(ok("https://www.broker.co.uk/confirm?t=1", allowed))
        self.assertTrue(ok("https://mail.broker.co.uk/confirm?t=1", allowed))
        self.assertTrue(ok("https://b.herokuapp.com/confirm", ["https://b.herokuapp.com/optout"]))
        self.assertTrue(ok("https://www.example.com/optout/confirm", ["https://example.com/optout"]))

    def test_lookalike_suffix_and_sibling_hosts_are_refused(self) -> None:
        allowed = ["https://broker.com/optout"]
        self.assertFalse(ok("https://notbroker.com/x", allowed))
        self.assertFalse(ok("https://broker.com.evil.net/x", allowed))
        # A sibling of an allowed subdomain is a different host; the person decides.
        self.assertFalse(ok("https://verify.broker.com/x", ["https://optout.broker.com/form"]))

    def test_shorteners_stay_blocked_and_fixture_still_passes(self) -> None:
        row = ryd_reply.check_links("https://bit.ly/a", ["https://bit.ly/optout"])[0]
        self.assertFalse(row["ok_to_open"])
        text = (FIXTURES / "verify_link.txt").read_text(encoding="utf-8")
        rows = ryd_reply.check_links(text, ["https://example.com/optout"])
        self.assertTrue(rows[0]["ok_to_open"])


if __name__ == "__main__":
    unittest.main()
