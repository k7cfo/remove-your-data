# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Wave 4c-1 tests: statutory action_log entries, CLI strictness, multi-person scoping, and resilient rendering."""
from __future__ import annotations

import email.message
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

import test_ryd as support

ryd = support.ryd
FORM = "application/x-www-form-urlencoded"


class FakeHandler(ryd.Handler):
    def __init__(
        self,
        headers: dict[str, str],
        *,
        client: tuple[str, int] = ("127.0.0.1", 50000),
        path: str = "/roster",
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


class CliActionLogAndScopingTests(support.WorkspaceCase):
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

    def test_law_requests_events_and_appeals_write_action_log_and_export_csv(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con, name="Casey Colorado")
            ryd.update_person(con, pid, region="CO")
            ryd.add_identifier(con, pid, "email", "casey.co@example.invalid")
            ryd.record_attestation(con, pid, "CO", attested_on="2026-11-01")
            req = ryd.create_law_request(
                con, pid, "Spokeo", rights=["delete"], on=date(2026, 11, 2), today=date(2026, 11, 2),
            )
            ryd.law_request_event(con, req["id"], "received", "2026-11-02")
            ryd.law_request_event(con, req["id"], "extended", "2026-11-10")
            ryd.create_law_appeal(con, req["id"])
            ryd.law_request_event(con, req["id"], "closed", "2026-11-20")
            con.commit()

            actions = [
                row[0]
                for row in con.execute(
                    "SELECT action FROM action_log WHERE person_id = ? ORDER BY id",
                    (pid,),
                )
            ]
            self.assertEqual(
                actions,
                ["law_request", "law_received", "law_extended", "law_appeal", "law_closed"],
            )
            csv_text = ryd.render_evidence_csv(con, pid)
            for act in ("law_request", "law_received", "law_extended", "law_appeal", "law_closed"):
                self.assertIn(act, csv_text)

    def test_intake_complete_rejects_overflow_id_and_parser_disables_abbrev(self) -> None:
        with self.assertRaises(SystemExit) as ctx:
            with redirect_stderr(io.StringIO()):
                ryd.build_parser().parse_args([
                    "intake-complete", "--workspace", str(self.workspace),
                    "--person-id", "99999999999999999999",
                ])
        self.assertEqual(ctx.exception.code, 2)

        # allow_abbrev=False prevents accidental prefix matching like --con -> --confirm or --all -> --allow-max.
        for argv in (
            ["attest-residency", "--workspace", str(self.workspace), "--person-id", "1", "--region", "CA", "--con"],
            ["serp-check", "--workspace", str(self.workspace), "--all"],
            ["settings", "--workspace", str(self.workspace), "--ap"],
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(SystemExit) as exc:
                    with redirect_stderr(io.StringIO()):
                        ryd.build_parser().parse_args(argv)
                self.assertEqual(exc.exception.code, 2)

    def test_multi_person_report_image_path_and_nav_scoping(self) -> None:
        with self.connect() as con:
            p1 = support.add_primary(con, name="Primary Person")
            ryd.add_identifier(con, p1, "email", "primary@example.invalid")
            p2 = ryd.add_family_member(
                con,
                {"legal_name": "Second Person", "relationship": "spouse", "consent_basis": "authorized_agent"},
            )
            ryd.add_identifier(con, p2, "email", "second@example.invalid")
            con.commit()

            rep2 = ryd.load_report(con, p2)
            dash2 = ryd.render_html(rep2, live=True)
            self.assertIn(f'href="/roster?p={p2}"', dash2)
            self.assertIn(f'href="/export.csv?p={p2}"', dash2)
            self.assertIn(f'href="/report.html?p={p2}"', dash2)
            self.assertIn(f'href="/landscape?p={p2}"', dash2)

            roster2 = ryd.render_roster(rep2)
            self.assertIn(f'<a href="/?p={p2}">report</a>', roster2)
            self.assertNotIn('class="who add on"', roster2)

        # Default report --image writes report-card.png; --person-id p2 writes report-card-p2.png.
        out1, err1 = io.StringIO(), io.StringIO()
        with redirect_stdout(out1), redirect_stderr(err1):
            rc1 = ryd.main(["report", "--workspace", str(self.workspace), "--image", "--backend", "stdlib"])
        self.assertEqual(rc1, 0, err1.getvalue())
        self.assertEqual(Path(out1.getvalue().strip()).name, "report-card.png")

        out2, err2 = io.StringIO(), io.StringIO()
        with redirect_stdout(out2), redirect_stderr(err2):
            rc2 = ryd.main([
                "report", "--workspace", str(self.workspace),
                "--person-id", str(p2), "--image", "--backend", "stdlib",
            ])
        self.assertEqual(rc2, 0, err2.getvalue())
        self.assertEqual(Path(out2.getvalue().strip()).name, f"report-card-p{p2}.png")

        # POST /roster error preserves ?p=<person_id> in redirect URL.
        body = urlencode({
            "action": "add_ident",
            "person_id": str(p2),
            "kind": "email",
            "value": "not-an-email",
        }).encode()
        handler = FakeHandler(
            {
                "Host": "127.0.0.1:8765",
                "Origin": "http://127.0.0.1:8765",
                "Content-Type": FORM,
                "Content-Length": str(len(body)),
            },
            path="/roster",
            body=body,
        )
        handler.do_POST()
        self.assertEqual(len(handler.redirected), 1)
        self.assertTrue(handler.redirected[0].startswith("/roster?err="))
        self.assertTrue(handler.redirected[0].endswith(f"&p={p2}"))

        # Unknown POST route returns 404 even with bad Content-Type (before read_post).
        bad_post = FakeHandler(
            {"Host": "127.0.0.1:8765", "Content-Type": "text/plain", "Content-Length": "4"},
            path="/unknown-route",
            body=b"test",
        )
        bad_post.do_POST()
        self.assertEqual([c for c, _ in bad_post.sent], [404])

    def test_cli_edge_guards_pack_reply_serve_settings_and_types(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con, name="Edge Tester")
            ryd.add_identifier(con, pid, "email", "edge@example.invalid")
            con.commit()

            # apply_settings rejects explicit empty cadence & non-numeric refresh cleanly.
            with self.assertRaisesRegex(ValueError, "Cadence"):
                ryd.apply_settings(con, {"cadence_hours": "", "anonymity_mode": "dedicated", "timezone": "UTC"})
            with self.assertRaisesRegex(ValueError, "Refresh"):
                ryd.apply_settings(con, {"refresh_seconds": "abc", "anonymity_mode": "dedicated", "timezone": "UTC"})

            # Malformed SQLite values in render helpers do not crash.
            self.assertEqual(ryd.cadence_label("bad"), "—")
            self.assertEqual(ryd.cadence_label(0), "—")
            self.assertIn("42", ryd.pill(42))
            self.assertEqual(ryd.scan_pack([{"kind": "name", "value": 12345, "scan": 1}])[0], '"12345"')

        # pack --person-id 999 prints no queries and warns cleanly on stderr.
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ryd.main(["pack", "--workspace", str(self.workspace), "--person-id", "999"])
        self.assertEqual(rc, 0)
        self.assertIn("no person 999", err.getvalue())

        # reply --filed refuses --text and --case-id.
        for extra in (["--text", "hello"], ["--case-id", "1"]):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                rc = ryd.main([
                    "reply", "--workspace", str(self.workspace),
                    "--person-id", str(pid), "--broker", "Spokeo",
                    "--filed", "--received", "2026-10-01", *extra,
                ])
            self.assertEqual(rc, 1)
            self.assertIn("--filed", err.getvalue())

        # serve --demo --workspace <in-repo> returns exit code 1 cleanly.
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = ryd.main(["serve", "--demo", "--workspace", str(support.REPO / "demo-inside-repo")])
        self.assertEqual(rc, 1)
        self.assertIn("outside this git clone", err.getvalue())

    def test_landscape_html_a11y_and_unknown_border(self) -> None:
        html = (support.REPO / "scripts" / "landscape.html").read_text(encoding="utf-8")
        self.assertIn('#landscape-counts tr[data-region="UNKNOWN"] th', html)
        self.assertIn('aria-describedby="landscape-history-note"', html)
        self.assertIn("slider.setAttribute('aria-describedby'", html)


if __name__ == "__main__":
    unittest.main()
