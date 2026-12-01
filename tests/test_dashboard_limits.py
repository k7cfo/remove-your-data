# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Dashboard connection timeout, cheap /health, and the private demo directory. Synthetic data only."""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import test_ryd as support

ryd = support.ryd


class TimeoutAndHealthTests(support.WorkspaceCase):
    def setUp(self) -> None:
        super().setUp()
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

    def test_default_handler_timeout_is_set(self) -> None:
        self.assertEqual(ryd.Handler.timeout, 15)

    def test_stalled_post_is_closed(self) -> None:
        with mock.patch.object(ryd.Handler, "timeout", 1):
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
            try:
                sock.sendall(
                    b"POST /roster HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    b"Content-Type: application/x-www-form-urlencoded\r\n"
                    b"Content-Length: 60000\r\n\r\nlegal_name=x"
                )
                start = time.monotonic()
                try:
                    while sock.recv(4096):
                        pass
                except ConnectionResetError:
                    pass
                self.assertLess(time.monotonic() - start, 8)
            finally:
                sock.close()

    def test_health_and_404_do_not_read_the_db(self) -> None:
        with mock.patch.object(ryd, "report_from_db", side_effect=AssertionError("db read")):
            for path, code in (("/health", 200), ("/nope", 404)):
                with self.subTest(path=path):
                    sock = socket.create_connection(("127.0.0.1", self.port), timeout=5)
                    try:
                        sock.sendall(f"GET {path} HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n".encode())
                        data = b""
                        while chunk := sock.recv(4096):
                            data += chunk
                    finally:
                        sock.close()
                    self.assertTrue(data.startswith(f"HTTP/1.0 {code}".encode()), data[:40])


class DemoDirTests(unittest.TestCase):
    def test_demo_does_not_use_a_predictable_tmp_path(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-test-") as tmp:
            decoy = Path(tmp) / "decoy"
            decoy.mkdir()
            (Path(tmp) / "ryd-demo").symlink_to(decoy)
            args = argparse.Namespace(demo=True, workspace=None, host="127.0.0.1", port=0)
            err = io.StringIO()
            with mock.patch.object(tempfile, "tempdir", tmp), \
                    mock.patch.object(ryd, "serve") as serve, \
                    contextlib.redirect_stderr(err):
                self.assertEqual(ryd.cmd_serve(args), 0)
            db = Path(serve.call_args.args[0])
            workspace = db.parent
            self.assertNotEqual(workspace.resolve(), decoy.resolve())
            self.assertEqual(os.listdir(decoy), [])
            self.assertEqual(workspace.parent, Path(tmp))
            self.assertTrue(workspace.name.startswith("ryd-demo-"))
            self.assertEqual(stat.S_IMODE(workspace.stat().st_mode), 0o700)
            self.assertIn(str(workspace), err.getvalue())


if __name__ == "__main__":
    unittest.main()
