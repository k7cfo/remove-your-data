# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Strict Host parsing, fail-closed Referer, case-insensitive paused. Synthetic data only."""
from __future__ import annotations

import types

import test_ryd as support

ryd = support.ryd


def fake_handler(**headers: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(headers=headers, allow_remote_preview=False)


class RequestTrustTests(support.WorkspaceCase):
    def test_host_must_be_exactly_a_loopback_name(self) -> None:
        for host in ("localhost", "LocalHost:8765", "127.0.0.1", "127.0.0.1:80", "[::1]", "[::1]:8765"):
            self.assertTrue(ryd.trusted_request_host(fake_handler(Host=host)), host)
        for host in ("evil.com\\@localhost", "user:pw@localhost", "localhost:abc", "localhost:123456",
                     "localhost.evil.com", "evil.com", "", "localhost/x", "::1"):
            self.assertFalse(ryd.trusted_request_host(fake_handler(Host=host)), host)

    def test_unusable_referer_is_refused(self) -> None:
        for referer in ("evil.com/x", "//evil.com/x", "file:///x", "javascript:alert(1)"):
            handler = fake_handler(Host="localhost:8765", Referer=referer)
            self.assertFalse(ryd.trusted_post_origin(handler), referer)

    def test_malformed_referer_and_origin_are_refused_not_raised(self) -> None:
        host = "localhost:8765"
        for header in ("Referer", "Origin"):
            for bad in ("http://[::1", "http://[::1/x", "http://[evil"):
                handler = fake_handler(Host=host, **{header: bad})
                self.assertFalse(ryd.trusted_post_origin(handler), (header, bad))

    def test_non_ascii_digit_port_is_refused(self) -> None:
        self.assertFalse(ryd.trusted_request_host(fake_handler(Host="localhost:\u0668\u0660")))

    def test_good_referer_and_no_referer_still_pass(self) -> None:
        host = "localhost:8765"
        self.assertTrue(ryd.trusted_post_origin(fake_handler(Host=host)))
        self.assertTrue(ryd.trusted_post_origin(fake_handler(Host=host, Referer=f"http://{host}/settings")))
        self.assertFalse(ryd.trusted_post_origin(fake_handler(Host=host, Referer="http://evil.com/settings")))

    def test_paused_is_case_insensitive(self) -> None:
        for raw, want in (("True", "1"), ("ON", "1"), (" Yes ", "1"), ("1", "1"), ("off", "0"), ("", "0")):
            with self.connect() as con:
                ryd.apply_settings(con, {"paused": raw})
                got = con.execute("SELECT value FROM config WHERE key = 'paused'").fetchone()[0]
            self.assertEqual(got, want, repr(raw))


if __name__ == "__main__":
    import unittest

    unittest.main()
