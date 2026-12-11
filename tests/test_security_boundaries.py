# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Security and privacy boundary regression tests for scripts/ryd.py. Synthetic data only."""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import sqlite3
import stat
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

import test_ryd as support

ryd = support.ryd
ryd_reply = ryd._reply_module()


class FakeReq(ryd.Handler):
    def __init__(
        self,
        path: str,
        headers: dict[str, str],
        *,
        client: tuple[str, int] = ("127.0.0.1", 50000),
        body: bytes = b"",
    ) -> None:
        self.path = path
        self.headers = headers
        self.client_address = client
        self.rfile = io.BytesIO(body)
        self.sent: list[tuple[int, bytes]] = []
        self.redirected: list[str] = []

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.sent.append((code, body))

    def _redirect(self, location: str) -> None:
        self.redirected.append(location)


class CoreSecurityBoundaryTests(support.WorkspaceCase):
    def test_init_workspace_refuses_symlinks_and_tightens_sidecars(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-sym-") as td:
            tdp = Path(td)
            outside = tdp / "outside.db"

            # Symlinked workspace root
            real_ws = tdp / "real_ws"
            real_ws.mkdir()
            sym_ws = tdp / "sym_ws"
            sym_ws.symlink_to(real_ws)
            with self.assertRaisesRegex(ValueError, "symlink"):
                ryd.init_workspace(sym_ws)

            # Symlinked takedown.db
            ws_db = tdp / "ws_db"
            ws_db.mkdir()
            (ws_db / "takedown.db").symlink_to(outside)
            with self.assertRaisesRegex(ValueError, "symlink"):
                ryd.init_workspace(ws_db)
            self.assertFalse(outside.exists())

            # Symlinked exports dir
            ws_exp = tdp / "ws_exp"
            ws_exp.mkdir()
            ext_dir = tdp / "ext_dir"
            ext_dir.mkdir()
            (ws_exp / "exports").symlink_to(ext_dir)
            with self.assertRaisesRegex(ValueError, "symlink"):
                ryd.init_workspace(ws_exp)

            # Existing loose DB and WAL/SHM sidecars are tightened to 0600
            ws_loose = tdp / "ws_loose"
            db = ryd.init_workspace(ws_loose)
            wal = ws_loose / "takedown.db-wal"
            shm = ws_loose / "takedown.db-shm"
            for f in (db, wal, shm):
                if not f.exists():
                    f.write_bytes(b"")
                os.chmod(f, 0o644)
            ryd.init_workspace(ws_loose)
            for f in (db, wal, shm):
                if f.exists():
                    self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, f.name)

    def test_check_out_path_refuses_paths_inside_repo_clone(self) -> None:
        with self.assertRaisesRegex(ValueError, "git clone"):
            ryd.check_out_path(ryd.REPO / "leaked-report.html", self.workspace)

    def test_render_roster_escapes_untrusted_consent_basis(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            con.execute("UPDATE person SET consent_basis = '\"><script>alert(1)</script>' WHERE id = ?", (pid,))
            con.commit()
            html = ryd.render_roster(ryd.load_report(con, pid))
        self.assertNotIn('"><script>alert(1)</script>', html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)

    def test_roster_set_consent_refuses_corrupting_primary_subject(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            con.commit()
            with self.assertRaisesRegex(ValueError, "Primary subject consent"):
                ryd.apply_roster_post(con, {"action": "set_consent", "person_id": str(pid), "consent_basis": "unconfirmed"})
            with self.assertRaisesRegex(ValueError, "Primary subject consent"):
                ryd.apply_roster_post(con, {"action": "set_consent", "person_id": str(pid), "consent_basis": "parent_of_minor"})

    def test_serp_check_requires_primary_intake_and_hides_max_anonymity_name(self) -> None:
        with self.connect() as con:
            p1 = ryd.add_primary_person(con, "Primary Incomplete", country="US", region="CA")
            p2 = ryd.add_family_member(
                con, {"legal_name": "Family Ready", "relationship": "spouse", "consent_basis": "authorized_agent"}
            )
            ryd.add_identifier(con, p2, "email", "fam@example.com")
            con.commit()
            # load_report pack must also stay empty until primary finishes intake
            self.assertEqual(ryd.load_report(con, p2)["pack"], [])

        called = []
        args = argparse.Namespace(
            workspace=self.workspace, serpapi=True, allow_max=False, engines=None, person_id=None
        )
        err = io.StringIO()
        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(ryd, "serpapi_check", lambda *a, **k: called.append(a) or []), \
                mock.patch.object(ryd, "serpapi_account_left", lambda *_a, **_k: 50), \
                contextlib.redirect_stderr(err):
            rc = ryd.cmd_serp_check(args)
        self.assertEqual(rc, 1)
        self.assertEqual(called, [])
        self.assertIn("primary intake", err.getvalue())

        # Once primary finishes intake, max-anonymity skip must not print legal_name on stderr
        with self.connect() as con:
            ryd.complete_intake(con, p1)
            con.execute("UPDATE person SET anonymity_mode = 'max' WHERE id = ?", (p2,))
            con.commit()
        err2 = io.StringIO()
        with mock.patch.dict(os.environ, {"SERPAPI_API_KEY": "k"}), \
                mock.patch.object(ryd, "serpapi_check", lambda *a, **k: []), \
                mock.patch.object(ryd, "serpapi_account_left", lambda *_a, **_k: 50), \
                contextlib.redirect_stderr(err2):
            rc2 = ryd.cmd_serp_check(args)
        self.assertEqual(rc2, 0)
        self.assertNotIn("Family Ready", err2.getvalue())
        self.assertIn(f"person #{p2}", err2.getvalue())

    def test_load_report_unknown_person_id_returns_empty_queue(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            bid = ryd.broker_id_for(con, "AcmeBroker")
            ryd_reply.open_filed(con, person_id=pid, broker_id=bid, received_on="2026-10-01", today=date(2026, 10, 1))
            con.commit()
            rep = ryd.load_report(con, person_id=999, fallback=False)
        self.assertIsNone(rep["person"])
        self.assertEqual(rep["queue"]["items"], [])
        self.assertEqual(rep["queue"]["counts"], {"needs_you": 0, "waiting": 0, "overdue": 0, "gone": 0})

    def test_serve_loopback_keeps_host_guard_even_under_preview_env(self) -> None:
        with self.connect() as con:
            ryd.seed_demo(con)
            con.commit()
        saved = (getattr(ryd.Handler, "db_path", None), ryd.Handler.allow_remote_preview)
        try:
            with mock.patch.dict(os.environ, {"RYD_PREVIEW": "1"}), \
                    mock.patch.object(ryd, "ThreadingHTTPServer", side_effect=KeyboardInterrupt), \
                    contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(KeyboardInterrupt):
                    ryd.serve(self.db, "127.0.0.1", 0, allow_preview=True)
            self.assertFalse(ryd.Handler.allow_remote_preview)
        finally:
            if saved[0] is not None:
                ryd.Handler.db_path = saved[0]
            ryd.Handler.allow_remote_preview = saved[1]

    def test_remote_preview_blocks_roster_post_and_non_sample_get(self) -> None:
        saved = (getattr(ryd.Handler, "db_path", None), ryd.Handler.allow_remote_preview)
        try:
            ryd.Handler.db_path = self.db
            ryd.Handler.allow_remote_preview = True
            body = b"action=add_person&legal_name=Intruder"
            req = FakeReq(
                "/roster",
                {"Host": "preview.example", "Content-Type": "application/x-www-form-urlencoded", "Content-Length": str(len(body))},
                client=("203.0.113.9", 50000),
                body=body,
            )
            req.do_POST()
            self.assertEqual(req.sent[0][0], 403)

            # Without config.sample set, remote GET is also refused with 403
            g = FakeReq("/", {"Host": "preview.example"}, client=("203.0.113.9", 50000))
            g.do_GET()
            self.assertEqual(g.sent[0][0], 403)
        finally:
            if saved[0] is not None:
                ryd.Handler.db_path = saved[0]
            ryd.Handler.allow_remote_preview = saved[1]

    def test_sec_fetch_site_cross_site_bad_ipv6_url_and_sanitized_post_db_errors(self) -> None:
        saved = (getattr(ryd.Handler, "db_path", None), ryd.Handler.allow_remote_preview)
        try:
            ryd.Handler.db_path = self.db
            ryd.Handler.allow_remote_preview = False

            # Sec-Fetch-Site: cross-site rejected even without Origin/Referer
            csrf = FakeReq(
                "/settings",
                {"Host": "127.0.0.1:8765", "Sec-Fetch-Site": "cross-site", "Content-Type": "application/x-www-form-urlencoded", "Content-Length": "0"},
            )
            csrf.do_POST()
            self.assertEqual(csrf.sent[0][0], 403)

            # Malformed IPv6 request target returns 400 instead of uncaught ValueError
            bad_get = FakeReq("//[::1/", {"Host": "127.0.0.1:8765"})
            bad_get.do_GET()
            self.assertEqual(bad_get.sent[0][0], 400)
            bad_post = FakeReq("//[::1/", {"Host": "127.0.0.1:8765"})
            bad_post.do_POST()
            self.assertEqual(bad_post.sent[0][0], 400)

            # SQLite error on POST does not leak secret/SQL text in redirect Location
            body = b"cadence_hours=24"
            with mock.patch.object(ryd, "connect", side_effect=sqlite3.OperationalError("/secret/path table person")), \
                    contextlib.redirect_stderr(io.StringIO()):
                p = FakeReq(
                    "/settings",
                    {"Host": "127.0.0.1:8765", "Content-Type": "application/x-www-form-urlencoded", "Content-Length": str(len(body))},
                    body=body,
                )
                p.do_POST()
            self.assertEqual(p.redirected, ["/settings?err=Database%20error."])
        finally:
            if saved[0] is not None:
                ryd.Handler.db_path = saved[0]
            ryd.Handler.allow_remote_preview = saved[1]


if __name__ == "__main__":
    unittest.main()
