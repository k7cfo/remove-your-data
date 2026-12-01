# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Reply parsing stays bounded on hostile input. Synthetic data only."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

import test_ryd as support

ryd_reply = support.ryd._reply_module()

HEAD = b"From: a@b.example\nSubject: x\nContent-Type: text/html\n\n"


class ReplyLimitTests(unittest.TestCase):
    def test_many_open_brackets_is_fast(self) -> None:
        start = time.monotonic()
        text, domain = ryd_reply.parse_eml(HEAD + b"<" * 200_000)
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual(domain, "b.example")
        self.assertIn("Subject: x", text)

    def test_unclosed_tag_pairs_are_fast(self) -> None:
        start = time.monotonic()
        ryd_reply.parse_eml(HEAD + b"<a" * 100_000)
        self.assertLess(time.monotonic() - start, 1.0)

    def test_very_long_tag_is_stripped_whole(self) -> None:
        href = "https://track.example/" + "a" * 2500
        body = f'<a href="{href}" title="your data has been removed">click</a>'.encode()
        text, _ = ryd_reply.parse_eml(HEAD + body)
        # The long tag's ATTRIBUTE TEXT must never reach the classifier. Whether the href target is
        # surfaced (so link checking can see it) is a separate choice and may go either way.
        self.assertNotIn("removed", text)
        self.assertNotEqual(ryd_reply.classify(text)["reply_class"], "removed")
        self.assertNotIn("title=", text)
        self.assertIn("track.example", text)  # PR41 surfaces href targets so the link guard sees them
        self.assertNotIn("<", text)
        self.assertIn("click", text)
        for url in ryd_reply.extract_urls(text):
            self.assertTrue(url.startswith("https://track.example/"), url)

    def test_normal_tags_still_stripped(self) -> None:
        text, _ = ryd_reply.parse_eml(HEAD + b"<p>Your <b>data</b> was removed</p>")
        self.assertNotIn("<", text)
        self.assertIn("removed", text)

    def test_oversized_file_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "big.txt"
            path.write_bytes(b"a" * (ryd_reply.MAX_REPLY_BYTES + 1))
            with self.assertRaises(ValueError) as ctx:
                ryd_reply.read_message(path)
            self.assertIn("2 MB", str(ctx.exception))

    def test_file_at_limit_is_read(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ok.txt"
            path.write_bytes(b"a" * ryd_reply.MAX_REPLY_BYTES)
            body, _ = ryd_reply.read_message(path)
            self.assertEqual(len(body), ryd_reply.MAX_REPLY_BYTES)

    def test_deep_multipart_is_value_error(self) -> None:
        depth = 3000
        lines = ["From: a@b.example", "Subject: x", 'Content-Type: multipart/mixed; boundary="b0"', ""]
        for i in range(depth):
            lines += [f"--b{i}", f'Content-Type: multipart/mixed; boundary="b{i + 1}"', ""]
        raw = "\n".join(lines).encode()
        with self.assertRaises(ValueError):
            ryd_reply.parse_eml(raw)


if __name__ == "__main__":
    unittest.main()
