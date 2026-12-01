# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""A database error in the dashboard is an HTTP 500, not a dropped connection."""
from __future__ import annotations

import contextlib
import http.client
import io
import sqlite3
import threading
import unittest
from unittest import mock

import test_ryd as support

ryd = support.ryd
SECRET = "/very/secret/path/takedown.db SELECT * FROM person"


def _boom(*args, **kwargs):
    raise sqlite3.OperationalError(SECRET)


class DashboardDbErrorTests(support.WorkspaceCase):
    def setUp(self) -> None:
        super().setUp()
        with self.connect() as con:
            support.add_primary(con)
            con.commit()
        ryd.Handler.db_path = self.db
        ryd.Handler.allow_remote_preview = False
        self.server = ryd.ThreadingHTTPServer(("127.0.0.1", 0), ryd.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = int(self.server.server_address[1])

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        super().tearDown()

    def request(self, method: str, path: str, body: str | None = None, headers: dict[str, str] | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        payload = response.read()
        result = response.status, {k.lower(): v for k, v in response.getheaders()}, payload
        conn.close()
        return result

    def test_report_error_is_500_without_details(self) -> None:
        for path in ("/", "/report.html", "/roster", "/settings", "/landscape"):
            with self.subTest(path=path), mock.patch.object(ryd, "report_from_db", _boom):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    status, headers, body = self.request("GET", path)
                self.assertEqual(status, 500)
                self.assertEqual(body, b"database error\n")
                self.assertEqual(headers["cache-control"], "no-store")
                self.assertEqual(headers["x-content-type-options"], "nosniff")
                self.assertNotIn(b"secret", body)
                self.assertNotIn("secret", err.getvalue())
                self.assertIn("database error", err.getvalue())

    def test_export_csv_error_is_500(self) -> None:
        with mock.patch.object(ryd, "render_evidence_csv", _boom), \
                contextlib.redirect_stderr(io.StringIO()):
            status, headers, body = self.request("GET", "/export.csv")
        self.assertEqual(status, 500)
        self.assertEqual(body, b"database error\n")
        self.assertIn("frame-ancestors 'none'", headers["content-security-policy"])

    def test_post_connect_error_is_a_redirect(self) -> None:
        origin = {
            "Origin": f"http://127.0.0.1:{self.port}",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        for path in ("/roster", "/settings"):
            with self.subTest(path=path), mock.patch.object(ryd, "connect", _boom):
                status, headers, _ = self.request("POST", path, "action=add_ident&person_id=1", origin)
                self.assertEqual(status, 303)
                self.assertTrue(headers["location"].startswith(path + "?err="))

    def test_health_still_ok(self) -> None:
        status, _, body = self.request("GET", "/health")
        self.assertEqual((status, body), (200, b"ok\n"))


if __name__ == "__main__":
    unittest.main()
