# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Reply file decoding and MIME ingestion hardening. Synthetic only."""
from __future__ import annotations

import base64
import tempfile
import unittest
from datetime import date
from pathlib import Path

import test_ryd as support

ryd_reply = support.ryd._reply_module()

TEXT = (
    "Hello Sam Example,\n\nYour listing hasn’t been seen again: it has been removed "
    "from our site. The opt-out is complete.\n\nExample Broker\n"
)
EML = "From: Broker <privacy@example.com>\nSubject: Your request\n\n" + TEXT


class EncodingAndMimeTests(unittest.TestCase):
    def read(self, name: str, data: bytes) -> tuple[str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / name
            path.write_bytes(data)
            return ryd_reply.read_message(path)

    def test_every_encoding_gives_the_same_text_and_class(self) -> None:
        variants = {
            "utf-8": TEXT.encode("utf-8"),
            "utf-8-sig": TEXT.encode("utf-8-sig"),
            "utf-16-le-bom": b"\xff\xfe" + TEXT.encode("utf-16-le"),
            "utf-16-be-bom": b"\xfe\xff" + TEXT.encode("utf-16-be"),
            "utf-32-le-bom": b"\xff\xfe\x00\x00" + TEXT.encode("utf-32-le"),
            "utf-32-be-bom": b"\x00\x00\xfe\xff" + TEXT.encode("utf-32-be"),
            "cp1252": TEXT.encode("cp1252"),
        }
        for label, data in variants.items():
            text, domain = self.read("reply.txt", data)
            self.assertEqual(text, TEXT, label)
            self.assertNotIn("\ufffd", text, label)
            self.assertEqual(ryd_reply.classify(text)["reply_class"], "removed", label)
            self.assertEqual(domain, "")

    def test_fixture_in_utf16_is_not_garbage(self) -> None:
        fixture = Path(__file__).parent / "fixtures" / "replies" / "removed.txt"
        want = fixture.read_text(encoding="utf-8")
        text, _ = self.read("removed.txt", b"\xff\xfe" + want.encode("utf-16-le"))
        self.assertEqual(text, want)
        self.assertEqual(ryd_reply.classify(text)["reply_class"], "removed")

    def test_bom_does_not_defeat_the_eml_sniff(self) -> None:
        for label, data in (
            ("utf-8-sig", EML.encode("utf-8-sig")),
            ("utf-16-le-bom", b"\xff\xfe" + EML.encode("utf-16-le")),
            ("utf-32-le-bom", b"\xff\xfe\x00\x00" + EML.encode("utf-32-le")),
        ):
            for fname in ("reply.txt", "reply.eml"):
                with self.subTest(label=label, fname=fname):
                    text, domain = self.read(fname, data)
                    self.assertEqual(domain, "example.com")
                    self.assertTrue(text.startswith("Subject: Your request"))
                    self.assertEqual(ryd_reply.classify(text)["reply_class"], "removed")

    def test_direct_parse_eml_handles_bom(self) -> None:
        for label, data in (
            ("utf-8-sig", EML.encode("utf-8-sig")),
            ("utf-16-le-bom", b"\xff\xfe" + EML.encode("utf-16-le")),
            ("utf-32-le-bom", b"\xff\xfe\x00\x00" + EML.encode("utf-32-le")),
        ):
            with self.subTest(label=label):
                text, domain = ryd_reply.parse_eml(data)
                self.assertEqual(domain, "example.com")
                self.assertTrue(text.startswith("Subject: Your request"))
                self.assertEqual(ryd_reply.classify(text)["reply_class"], "removed")

    def test_plain_utf8_eml_bytes_still_parse(self) -> None:
        text, domain = self.read("reply.eml", EML.encode("utf-8"))
        self.assertEqual(domain, "example.com")
        self.assertIn("removed", text)

    def test_decode_bytes_falls_back_to_cp1252(self) -> None:
        text, _ = ryd_reply._decode_bytes(b"caf\xe9 \x92")
        self.assertEqual(text, "caf\u00e9 \u2019")

    def test_evidence_saved_is_the_decoded_text(self) -> None:
        text, _ = self.read("reply.txt", b"\xff\xfe" + TEXT.encode("utf-16-le"))
        with tempfile.TemporaryDirectory() as tmp:
            saved = ryd_reply._save_evidence(Path(tmp), text, date(2026, 3, 1))
            self.assertEqual(Path(saved).read_text(encoding="utf-8"), TEXT)

    def test_oversized_utf16_file_still_rejected(self) -> None:
        data = b"\xff\xfe" + ("a" * (ryd_reply.MAX_REPLY_BYTES // 2 + 10)).encode("utf-16-le")
        self.assertGreater(len(data), ryd_reply.MAX_REPLY_BYTES)
        with self.assertRaises(ValueError) as ctx:
            self.read("big.txt", data)
        self.assertIn("2 MB", str(ctx.exception))

    def test_unusual_mime_charsets_fall_back_to_utf8_without_crashing(self) -> None:
        for charset in ("idna", "utf-8\x00", "punycode"):
            with self.subTest(charset=charset):
                raw = (
                    f"From: Broker <privacy@example.com>\nSubject: Update\n"
                    f"Content-Type: text/plain; charset=\"{charset}\"\n\n"
                    "Your profile has been removed.\n"
                ).encode("utf-8")
                text, domain = ryd_reply.parse_eml(raw)
                self.assertEqual(domain, "example.com")
                self.assertIn("Your profile has been removed.", text)
                self.assertEqual(ryd_reply.classify(text)["reply_class"], "removed")

    def test_attachments_and_embedded_rfc822_are_not_scooped_into_body(self) -> None:
        raw = (
            "From: Broker <privacy@example.com>\n"
            "Subject: Ticket 101\n"
            "MIME-Version: 1.0\n"
            "Content-Type: multipart/mixed; boundary=MIX\n\n"
            "--MIX\n"
            "Content-Type: text/plain; charset=utf-8\n\n"
            "We have received your request and it is under review.\n"
            "--MIX\n"
            "Content-Type: text/plain; charset=utf-8\n"
            "Content-Disposition: attachment; filename=\"policy.txt\"\n\n"
            "Some requests require a government ID or passport.\n"
            "--MIX\n"
            "Content-Type: message/rfc822\n\n"
            "From: Someone <other@example.org>\n"
            "Subject: Forwarded\n"
            "Content-Type: text/plain; charset=utf-8\n\n"
            "Please upload a copy of your ID to continue.\n"
            "--MIX--\n"
        ).encode("utf-8")
        text, domain = ryd_reply.parse_eml(raw)
        self.assertEqual(domain, "example.com")
        self.assertNotIn("government ID", text)
        self.assertNotIn("copy of your ID", text)
        self.assertEqual(ryd_reply.classify(text)["reply_class"], "acknowledged")

    def test_txt_exports_with_standard_leading_rfc5322_headers_parse_as_eml(self) -> None:
        b64_body = base64.b64encode(b"Your profile has been removed.\n").decode("ascii")
        for lead in (
            "Delivered-To: sam.example@example.org\n",
            "ARC-Seal: i=1; a=rsa-sha256; d=example.org; s=arc;\n",
            "DKIM-Signature: v=1; a=rsa-sha256; d=example.com;\n",
            "MIME-Version: 1.0\n",
            "Message-ID: <abc@example.com>\n",
            "Date: Fri, 01 May 2026 12:00:00 +0000\n",
        ):
            with self.subTest(lead=lead.split(":", 1)[0]):
                raw = (
                    lead
                    + "From: Broker <privacy@example.com>\n"
                    + "Subject: Removal confirmation\n"
                    + "Content-Type: text/plain; charset=utf-8\n"
                    + "Content-Transfer-Encoding: base64\n\n"
                    + b64_body
                    + "\n"
                ).encode("utf-8")
                text, domain = self.read("gmail-export.txt", raw)
                self.assertEqual(domain, "example.com")
                self.assertIn("Your profile has been removed.", text)
                self.assertEqual(ryd_reply.classify(text)["reply_class"], "removed")

    def test_plain_note_starting_with_date_stays_plain_text(self) -> None:
        note = "Date: 2026-05-01\nYour profile has been removed.\n"
        text, domain = self.read("notes.txt", note.encode("utf-8"))
        self.assertEqual(domain, "")
        self.assertEqual(text, note)
        self.assertEqual(ryd_reply.classify(text)["reply_class"], "removed")


if __name__ == "__main__":
    unittest.main()
