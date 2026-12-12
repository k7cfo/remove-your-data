# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Wave 5 tests: static docs site security headers, canonical host, links, a11y, and UX hygiene."""
from __future__ import annotations

import re
import unittest

import test_ryd as support

DOCS = support.REPO / "docs"
HTML_PAGES = ("index.html", "privacy.html", "press-kit.html", "watch-feature.html", "watch.html")


class DocsSiteHygieneTests(unittest.TestCase):
    def test_headers_include_csp_and_hsts(self) -> None:
        headers = (DOCS / "_headers").read_text(encoding="utf-8")
        self.assertIn("Strict-Transport-Security:", headers)
        self.assertIn("Content-Security-Policy:", headers)
        self.assertIn("object-src 'none'", headers)
        self.assertIn("connect-src 'none'", headers)

    def test_every_html_page_uses_canonical_app_host_favicon_and_no_split_brain_urls(self) -> None:
        for name in HTML_PAGES:
            with self.subTest(page=name):
                text = (DOCS / name).read_text(encoding="utf-8")
                self.assertIn('rel="canonical"', text)
                self.assertIn("https://removeyourdata.app/", text)
                self.assertIn('href="favicon.svg"', text)
                self.assertNotIn("k7cfo.github.io", text)
                self.assertNotIn('src=""', text)
                if name != "index.html":
                    self.assertIn('href="index.html"', text)

    def test_index_html_links_privacy_html_and_has_no_raw_markdown_backticks(self) -> None:
        text = (DOCS / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="privacy.html"', text)
        self.assertNotIn('href="PRIVACY.md"', text)
        self.assertIn("lightboxClose", text)
        self.assertIn("copyToClipboard", text)
        self.assertIn("clearSimTimers", text)
        self.assertIn("$429/yr", text)
        self.assertIn("$2,145", text)
        # No raw Markdown backtick phrases left inside HTML copy outside <script>.
        before_script = text.split("<script>", 1)[0]
        self.assertNotRegex(before_script, r"`[^`]+`")

    def test_press_kit_separates_copy_button_from_copy_body(self) -> None:
        text = (DOCS / "press-kit.html").read_text(encoding="utf-8")
        self.assertEqual(len(re.findall(r'class="copy-head"', text)), 3)
        self.assertEqual(len(re.findall(r'class="copy-body" id="x[123]"', text)), 3)
        self.assertNotIn("replace(/^COPY", text)
        self.assertIn("execCommand('copy')", text)


if __name__ == "__main__":
    unittest.main()
