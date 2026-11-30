# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import argparse
import contextlib
import io
import socket
import threading
import unittest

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


if __name__ == "__main__":
    unittest.main()
