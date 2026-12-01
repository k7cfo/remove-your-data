# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import argparse
import contextlib
import http.client
import io
import socket
import threading
import unittest
from unittest import mock
from urllib.parse import urlencode

import test_ryd as support

ryd = support.ryd
HUGE = "99999999999999999999"


class RowIdTests(unittest.TestCase):
    def test_in_range_ids_parse(self) -> None:
        self.assertEqual(ryd.row_id("12"), 12)
        self.assertEqual(ryd.row_id(None), 0)
        self.assertEqual(ryd.row_id(" "), 0)

    def test_non_numeric_and_empty_ids_say_invalid_id(self) -> None:
        for raw in ("abc", "1.5", "12x", "", "0x10", "1 2"):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as cm:
                    ryd.row_id(raw)
                self.assertEqual(str(cm.exception), "Invalid id.")

    def test_out_of_range_ids_are_value_errors(self) -> None:
        for raw in (HUGE, "-1", str(2**63)):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    ryd.row_id(raw)


class BindTests(support.WorkspaceCase):
    def test_bad_port_is_a_message_not_a_traceback(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            ryd.serve(self.db, "127.0.0.1", 99999)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("Cannot listen", err.getvalue())

    @unittest.skipUnless(socket.has_ipv6, "no IPv6 on this host")
    def test_ipv6_loopback_binds(self) -> None:
        try:
            probe = socket.socket(socket.AF_INET6)
            probe.bind(("::1", 0))
            probe.close()
        except OSError:
            self.skipTest("::1 is not available")
        ryd.Handler.db_path = self.db
        httpd = ryd.ThreadingHTTPServerV6(("::1", 0), ryd.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            port = httpd.server_address[1]
            import http.client

            conn = http.client.HTTPConnection("::1", port, timeout=3)
            conn.request("GET", "/health", headers={"Host": f"[::1]:{port}"})
            self.assertEqual(conn.getresponse().status, 200)
            conn.close()
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)


class PortZeroBannerTests(support.WorkspaceCase):
    def test_banner_shows_the_port_the_os_bound(self) -> None:
        class Bound(Exception):
            pass

        seen: list = []

        def stop_instead_of_serving(httpd) -> None:
            seen.append(httpd.server_address[1])
            httpd.server_close()
            raise Bound

        err = io.StringIO()
        with mock.patch.object(ryd.ThreadingHTTPServer, "serve_forever", stop_instead_of_serving), \
                contextlib.redirect_stderr(err), self.assertRaises(Bound):
            ryd.serve(self.db, "127.0.0.1", 0)
        self.assertEqual(len(seen), 1)
        self.assertNotEqual(seen[0], 0)
        self.assertIn(f"Dashboard http://127.0.0.1:{seen[0]}/", err.getvalue())
        self.assertNotIn("127.0.0.1:0/", err.getvalue())


class SampleFlagTests(support.WorkspaceCase):
    def test_real_data_from_the_cli_clears_the_demo_flag(self) -> None:
        with self.connect() as con:
            ryd.seed_demo(con)
            con.commit()
        args = argparse.Namespace(workspace=self.workspace, person_id=1, kind="alias", value="Real Name")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ryd.cmd_add_ident(args), 0)
        with self.connect(readonly=True) as con:
            row = con.execute("SELECT value FROM config WHERE key = 'sample'").fetchone()
        self.assertIsNone(row)


class DashboardClearsSampleFlagTests(support.WorkspaceCase):
    """Real data typed into the dashboard ends demo mode, so an off-loopback preview is refused."""

    def setUp(self) -> None:
        super().setUp()
        with self.connect() as con:
            ryd.seed_demo(con)
            con.commit()

    def sample_row(self):
        with self.connect(readonly=True) as con:
            return con.execute("SELECT value FROM config WHERE key = 'sample'").fetchone()

    def assert_preview_refused(self) -> None:
        err = io.StringIO()
        # If serve() got past its checks it would bind; fail loudly instead of hanging.
        never_bind = mock.Mock(side_effect=AssertionError("serve() tried to bind off loopback"))
        with mock.patch.dict("os.environ", {"RYD_PREVIEW": "1"}), \
                mock.patch.object(ryd, "ThreadingHTTPServer", never_bind), \
                contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            ryd.serve(self.db, "127.0.0.2", 0, allow_preview=True)
        self.assertEqual(cm.exception.code, 2)
        self.assertIn("not synthetic demo data", err.getvalue())

    def test_dashboard_post_add_ident_clears_sample_and_preview_refuses(self) -> None:
        self.assertIsNotNone(self.sample_row())
        ryd.Handler.db_path = self.db
        ryd.Handler.allow_remote_preview = False
        httpd = ryd.ThreadingHTTPServer(("127.0.0.1", 0), ryd.Handler)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            port = int(httpd.server_address[1])
            host = f"127.0.0.1:{port}"
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            conn.request(
                "POST", "/roster",
                urlencode({"action": "add_ident", "person_id": "1", "kind": "alias", "value": "Synthetic Realname"}),
                {"Host": host, "Origin": f"http://{host}", "Content-Type": "application/x-www-form-urlencoded"},
            )
            response = conn.getresponse()
            response.read()
            conn.close()
            self.assertEqual(response.status, 303)
            self.assertEqual(response.getheader("Location"), "/roster?p=1")
        finally:
            httpd.shutdown()
            httpd.server_close()
            thread.join(timeout=2)
        self.assertIsNone(self.sample_row())
        self.assert_preview_refused()

    def test_dashboard_add_person_clears_sample(self) -> None:
        with self.connect() as con:
            ryd.apply_roster_post(con, {"action": "add_person", "legal_name": "Synthetic Relative",
                                        "relationship": "spouse", "consent_basis": "authorized_agent"})
            con.commit()
        self.assertIsNone(self.sample_row())
        self.assert_preview_refused()

    def test_dashboard_set_consent_clears_sample(self) -> None:
        with self.connect() as con:
            ryd.apply_roster_post(con, {"action": "set_consent", "person_id": "1", "consent_basis": "self"})
            con.commit()
        self.assertIsNone(self.sample_row())
        self.assert_preview_refused()

    def test_untouched_demo_still_allows_the_preview_check(self) -> None:
        # seed_demo inserts directly, so the flag survives and serve() goes on to bind.
        with mock.patch.dict("os.environ", {"RYD_PREVIEW": "1"}), \
                mock.patch.object(ryd, "ThreadingHTTPServer", side_effect=OSError("stub")), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            ryd.serve(self.db, "127.0.0.2", 0, allow_preview=True)
        self.assertEqual(cm.exception.code, 2)
        self.assertIsNotNone(self.sample_row())


if __name__ == "__main__":
    unittest.main()
