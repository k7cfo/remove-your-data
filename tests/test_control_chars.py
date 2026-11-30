# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Control characters in names, identifiers, serp-check output and the server log. Synthetic data only."""
from __future__ import annotations

import contextlib
import io
import json
import unittest

import test_ryd as support

ryd = support.ryd


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class IdentifierTests(support.WorkspaceCase):
    def test_identifier_rejects_controls_bidi_and_length(self) -> None:
        bad = ["Jane\nDoe", "Jane\x1b]0;x\x07", "Jane\x7fDoe", "Jane\x9bDoe", "Jane‮Doe",
               "Jane⁦Doe", "Jane‏Doe", "a" * 257]
        with self.connect() as con:
            pid = support.add_primary(con)
            for value in bad:
                with self.subTest(value=value[:12]):
                    with self.assertRaises(ValueError):
                        ryd.add_identifier(con, pid, "alias", value)
            ryd.add_identifier(con, pid, "alias", "Jané Doe-Smith")
            ryd.add_identifier(con, pid, "alias", "a" * 256)

    def test_identifier_rejects_format_and_line_separator_characters(self) -> None:
        bad = ["Jane\u2028Doe", "Jane\u2029Doe", "Jane\u200bDoe", "Jane\u061cDoe",
               "Jane\ufeffDoe", "Jane\u00adDoe"]
        with self.connect() as con:
            pid = support.add_primary(con)
            for value in bad:
                with self.subTest(value=ascii(value)):
                    with self.assertRaises(ValueError):
                        ryd.add_identifier(con, pid, "alias", value)
            ryd.add_identifier(con, pid, "alias", "Jane Doe")  # ordinary space (Zs) stays
            ryd.add_identifier(con, pid, "alias", "Jane\u00a0Doe-Smith")  # no-break space (Zs) stays
            ryd.add_identifier(con, pid, "alias", "Jose\u0301 Nun\u0303ez")  # combining marks (Mn) stay

    def test_family_name_rejects_controls_and_length(self) -> None:
        with self.connect() as con:
            support.add_primary(con)
            for name in ("Kid\nName", "Kid‮Name", "k" * 129):
                with self.subTest(name=name[:8]):
                    with self.assertRaises(ValueError):
                        ryd.add_family_member(con, {"legal_name": name, "relationship": "child"})
            ryd.add_family_member(con, {"legal_name": "k" * 128, "relationship": "child"})


class SerpOutputTests(unittest.TestCase):
    def test_serp_rows_are_display_safe_and_marked_untrusted(self) -> None:
        body = {"organic_results": [{
            "link": "https://people.example/jane",
            "title": "Jane\x9b31m Doe‮",
            "snippet": "line1\nline2\x7f" + "x" * 1000,
        }]}
        opener = lambda req, timeout=0: Resp(json.dumps(body).encode())
        rows = ryd.serpapi_search("q", "google", "k", opener=opener)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row["untrusted"])
        for field in ("title", "snippet", "url"):
            self.assertTrue(row[field].isprintable(), field)
        dumped = json.dumps(row, ensure_ascii=False)
        self.assertNotIn("\x9b", dumped)
        self.assertNotIn("‮", dumped)
        self.assertEqual(row["title"], "Jane 31m Doe")
        self.assertLessEqual(len(row["snippet"]), 300)

    def test_display_safe(self) -> None:
        self.assertEqual(ryd.display_safe("a\tb\x1b[0mc⁧d", 50), "a b [0mc d")


class LogTests(unittest.TestCase):
    def test_log_message_strips_controls(self) -> None:
        handler = ryd.Handler.__new__(ryd.Handler)
        handler.client_address = ("127.0.0.1", 1)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            handler.log_message("%s", "a\x1bb\x9bc\x00d")
        out = err.getvalue()
        self.assertIn("a?b?c?d", out)
        self.assertEqual(out.count("\n"), 1)
        self.assertNotIn("\x1b", out)


if __name__ == "__main__":
    unittest.main()
