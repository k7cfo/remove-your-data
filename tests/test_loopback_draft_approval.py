# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Loopback-only draft review and POST /mark-sent approval tests. Synthetic data only."""
from __future__ import annotations

import email.message
import io
import unittest
from datetime import date
from unittest import mock
from urllib.parse import urlencode

import test_ryd as support

ryd = support.ryd
ryd_reply = ryd._reply_module()
ryd_report = ryd._report_module()
FORM = "application/x-www-form-urlencoded"


class FakeHandler(ryd.Handler):
    def __init__(
        self,
        headers: dict[str, str],
        *,
        client: tuple[str, int] = ("127.0.0.1", 50000),
        path: str = "/mark-sent",
        body: bytes = b"",
    ) -> None:
        self.headers = email.message.Message()
        for key, value in headers.items():
            self.headers[key] = value
        self.client_address = client
        self.path = path
        self.rfile = io.BytesIO(body)
        self.sent: list[tuple[int, bytes]] = []
        self.redirected: list[str] = []

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.sent.append((code, body))

    def _redirect(self, location: str) -> None:
        self.redirected.append(location)


class LoopbackDraftApprovalTests(support.WorkspaceCase):
    def setUp(self) -> None:
        super().setUp()
        self._saved = (
            getattr(ryd.Handler, "db_path", None),
            ryd.Handler.allow_remote_preview,
        )
        ryd.Handler.db_path = self.db
        ryd.Handler.allow_remote_preview = False

    def tearDown(self) -> None:
        if self._saved[0] is not None:
            ryd.Handler.db_path = self._saved[0]
        ryd.Handler.allow_remote_preview = self._saved[1]
        super().tearDown()

    def _seed_overdue_draft(self) -> tuple[int, int, str]:
        with self.connect() as con:
            pid = support.add_primary(con, name="Jordan Sentinel")
            ryd.add_identifier(con, pid, "email", "jordan.sentinel@example.invalid")
            ryd.record_attestation(con, pid, "CA", attested_on="2026-08-01")
            lid = ryd.add_listing(
                con,
                pid,
                "Spokeo",
                "https://www.spokeo.com/Jordan-Sentinel/California/p1",
                status="filed",
            )
            bid = int(
                con.execute(
                    "SELECT id FROM broker WHERE name = 'Spokeo'"
                ).fetchone()["id"]
            )
            opened = ryd_reply.open_filed(
                con,
                person_id=pid,
                broker_id=bid,
                listing_id=lid,
                received_on="2026-08-01",
                today=date(2026, 8, 1),
            )
            case_id = int(opened["case_id"])
            ryd_reply.prepare_next(con, today=date(2026, 10, 10), person_id=pid, persist=True)
            con.execute("INSERT OR REPLACE INTO config (key, value) VALUES ('sample', '1')")
            con.commit()
            row = con.execute(
                "SELECT draft_kind, draft_text FROM broker_case WHERE id = ?",
                (case_id,),
            ).fetchone()
            self.assertIsNotNone(row)
            self.assertTrue(row["draft_text"])
            return pid, case_id, str(row["draft_kind"])

    def test_draft_renders_only_on_local_live_dashboard_never_in_exports_or_cards(self) -> None:
        pid, case_id, kind = self._seed_overdue_draft()
        with mock.patch.object(ryd_reply, "default_today", return_value=date(2026, 10, 10)):
            with self.connect() as con:
                report = ryd.load_report(con, pid)
        self.assertIn(case_id, report["local_drafts"])
        draft_text = report["local_drafts"][case_id]["draft_text"]
        # Pick a distinctive multi-word line from the generated draft letter.
        draft_snippet = next(
            line.strip()
            for line in draft_text.splitlines()
            if "Jordan Sentinel" in line or "request" in line.lower()
        )

        # 1. Local live dashboard renders review box, copy button, /mark-sent form, and pauses meta refresh.
        live_html = ryd.render_html(report, live=True, hero=False, remote_preview=False)
        self.assertIn('class="draft-box"', live_html)
        self.assertIn(draft_snippet, live_html)
        self.assertIn('action="/mark-sent"', live_html)
        self.assertIn(f'name="case_id" value="{case_id}"', live_html)
        self.assertIn(f'name="step" value="{kind}"', live_html)
        self.assertIn("Copy letter", live_html)
        self.assertIn("I sent this letter", live_html)
        self.assertNotIn('http-equiv="refresh"', live_html)

        # 2. Static export, hero shot, and remote preview MUST NOT render draft text or /mark-sent.
        for label, kwargs in (
            ("static export", {"live": False, "hero": False, "remote_preview": False}),
            ("hero shot", {"live": True, "hero": True, "remote_preview": False}),
            ("remote preview", {"live": True, "hero": False, "remote_preview": True}),
        ):
            with self.subTest(mode=label):
                out = ryd.render_html(report, **kwargs)
                self.assertNotIn('class="draft-box"', out)
                self.assertNotIn('action="/mark-sent"', out)
                self.assertNotIn(draft_snippet, out)

        # 3. public_queue, recap, and chat report cards NEVER contain draft_text.
        self.assertNotIn(draft_snippet, str(report["queue"]))
        model = ryd_report.card_model(report)
        for text_out in (
            ryd_report.render_recap(report, model),
            ryd_report.render_md(model),
            ryd_report.render_text(model),
            ryd_report.render_json(model),
        ):
            self.assertNotIn(draft_snippet, text_out)
            self.assertNotIn("draft_text", text_out)

    def test_tampered_draft_hash_is_hidden_and_refused(self) -> None:
        pid, case_id, kind = self._seed_overdue_draft()
        with self.connect() as con:
            con.execute(
                "UPDATE broker_case SET draft_text = draft_text || ' tampered' WHERE id = ?",
                (case_id,),
            )
            con.commit()
        with mock.patch.object(ryd_reply, "default_today", return_value=date(2026, 10, 10)):
            with self.connect() as con:
                report = ryd.load_report(con, pid)
        self.assertNotIn(case_id, report["local_drafts"])
        html = ryd.render_html(report, live=True)
        self.assertNotIn('class="draft-box"', html)

        body = urlencode({"case_id": str(case_id), "step": kind, "person_id": str(pid)}).encode()
        handler = FakeHandler(
            {
                "Host": "127.0.0.1:8765",
                "Origin": "http://127.0.0.1:8765",
                "Content-Type": FORM,
                "Content-Length": str(len(body)),
            },
            path="/mark-sent",
            body=body,
        )
        with mock.patch.object(ryd_reply, "default_today", return_value=date(2026, 10, 10)):
            handler.do_POST()
        self.assertEqual(len(handler.redirected), 1)
        self.assertIn("err=", handler.redirected[0])
        self.assertIn("hash", handler.redirected[0].lower())

    def test_post_mark_sent_loopback_succeeds_and_renders_flash(self) -> None:
        pid, case_id, kind = self._seed_overdue_draft()
        body = urlencode({"case_id": str(case_id), "step": kind, "person_id": str(pid)}).encode()
        handler = FakeHandler(
            {
                "Host": "127.0.0.1:8765",
                "Origin": "http://127.0.0.1:8765",
                "Content-Type": FORM,
                "Content-Length": str(len(body)),
            },
            path="/mark-sent",
            body=body,
        )
        with mock.patch.object(ryd_reply, "default_today", return_value=date(2026, 10, 10)):
            handler.do_POST()
        self.assertEqual(handler.sent, [])
        self.assertEqual(handler.redirected, [f"/?p={pid}&ok=Marked%20sent."])

        with self.connect() as con:
            row = con.execute(
                "SELECT draft_status, silence_rung FROM broker_case WHERE id = ?",
                (case_id,),
            ).fetchone()
            self.assertEqual(row["draft_status"], "sent")
            self.assertEqual(int(row["silence_rung"]), 1)
            sample = con.execute("SELECT value FROM config WHERE key = 'sample'").fetchone()
            self.assertIsNone(sample)
            log_row = con.execute(
                "SELECT action FROM action_log WHERE person_id = ? AND action = 'mark_sent'",
                (pid,),
            ).fetchone()
            self.assertIsNotNone(log_row)

        # GET / with the redirect query renders the whitelisted flash banner.
        get_handler = FakeHandler(
            {"Host": "127.0.0.1:8765"},
            path=f"/?p={pid}&ok=Marked%20sent.",
        )
        with mock.patch.object(ryd_reply, "default_today", return_value=date(2026, 10, 10)):
            get_handler.do_GET()
        self.assertEqual(get_handler.sent[0][0], 200)
        page = get_handler.sent[0][1].decode("utf-8")
        self.assertIn("Marked sent.", page)
        self.assertNotIn('class="draft-box"', page)

    def test_post_mark_sent_blocks_csrf_non_loopback_and_remote_preview(self) -> None:
        pid, case_id, kind = self._seed_overdue_draft()
        body = urlencode({"case_id": str(case_id), "step": kind, "person_id": str(pid)}).encode()

        # 1. Cross-origin Origin header -> 403
        csrf = FakeHandler(
            {
                "Host": "127.0.0.1:8765",
                "Origin": "https://evil.example",
                "Content-Type": FORM,
                "Content-Length": str(len(body)),
            },
            path="/mark-sent",
            body=body,
        )
        csrf.do_POST()
        self.assertEqual([c for c, _ in csrf.sent], [403])

        # 2. Sec-Fetch-Site: cross-site -> 403
        fetch_csrf = FakeHandler(
            {
                "Host": "127.0.0.1:8765",
                "Sec-Fetch-Site": "cross-site",
                "Content-Type": FORM,
                "Content-Length": str(len(body)),
            },
            path="/mark-sent",
            body=body,
        )
        fetch_csrf.do_POST()
        self.assertEqual([c for c, _ in fetch_csrf.sent], [403])

        # 3. Non-loopback peer -> 403
        remote = FakeHandler(
            {
                "Host": "127.0.0.1:8765",
                "Content-Type": FORM,
                "Content-Length": str(len(body)),
            },
            client=("203.0.113.9", 40000),
            path="/mark-sent",
            body=body,
        )
        remote.do_POST()
        self.assertEqual([c for c, _ in remote.sent], [403])
        self.assertIn(b"loopback only", remote.sent[0][1])

        # 4. Remote preview mode -> 403 on POST /mark-sent and no drafts on GET /
        ryd.Handler.allow_remote_preview = True
        preview_post = FakeHandler(
            {
                "Host": "preview.example:8765",
                "Origin": "http://preview.example:8765",
                "Content-Type": FORM,
                "Content-Length": str(len(body)),
            },
            client=("203.0.113.9", 40000),
            path="/mark-sent",
            body=body,
        )
        preview_post.do_POST()
        self.assertEqual([c for c, _ in preview_post.sent], [403])
        self.assertIn(b"remote preview cannot mark drafts sent", preview_post.sent[0][1])

        preview_get = FakeHandler(
            {"Host": "preview.example:8765"},
            client=("203.0.113.9", 40000),
            path=f"/?p={pid}",
        )
        with mock.patch.object(ryd_reply, "default_today", return_value=date(2026, 10, 10)):
            preview_get.do_GET()
        self.assertEqual(preview_get.sent[0][0], 200)
        self.assertNotIn(b'class="draft-box"', preview_get.sent[0][1])
        self.assertNotIn(b'action="/mark-sent"', preview_get.sent[0][1])

        # Draft remains untouched after all rejected attempts.
        with self.connect() as con:
            row = con.execute("SELECT draft_status FROM broker_case WHERE id = ?", (case_id,)).fetchone()
            self.assertEqual(row["draft_status"], "awaiting_approval")

    def test_post_mark_sent_invalid_case_or_wrong_step_redirects_with_error(self) -> None:
        pid, case_id, _kind = self._seed_overdue_draft()
        for label, payload, expected in (
            ("non-numeric case_id", {"case_id": "abc", "person_id": str(pid)}, "Invalid"),
            ("wrong step", {"case_id": str(case_id), "step": "regulator", "person_id": str(pid)}, "awaiting"),
        ):
            with self.subTest(case=label):
                body = urlencode(payload).encode()
                handler = FakeHandler(
                    {
                        "Host": "127.0.0.1:8765",
                        "Origin": "http://127.0.0.1:8765",
                        "Content-Type": FORM,
                        "Content-Length": str(len(body)),
                    },
                    path="/mark-sent",
                    body=body,
                )
                with mock.patch.object(ryd_reply, "default_today", return_value=date(2026, 10, 10)):
                    handler.do_POST()
                self.assertEqual(handler.sent, [])
                self.assertEqual(len(handler.redirected), 1)
                self.assertIn("err=", handler.redirected[0])
                self.assertIn(expected.lower(), handler.redirected[0].lower())

        # Spoofed ?ok= on / is ignored by the flash whitelist.
        spoof = FakeHandler({"Host": "127.0.0.1:8765"}, path=f"/?p={pid}&ok=All+deleted!")
        with mock.patch.object(ryd_reply, "default_today", return_value=date(2026, 10, 10)):
            spoof.do_GET()
        self.assertEqual(spoof.sent[0][0], 200)
        self.assertNotIn(b"All deleted!", spoof.sent[0][1])


if __name__ == "__main__":
    unittest.main()
