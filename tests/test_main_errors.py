# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""main() reports database, file, pipe and encoding problems as one line, not a traceback."""

from __future__ import annotations

import contextlib
import io
import os
import re
import sqlite3
import subprocess
import sys
import unittest
import warnings
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ryd as support  # noqa: E402

ryd = support.ryd


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), warnings.catch_warnings():
        warnings.simplefilter("ignore")  # unclosed-sqlite ResourceWarnings are not what is under test
        code = ryd.main(argv)
    return code, out.getvalue(), err.getvalue()


class MainErrorTests(support.WorkspaceCase):
    def ws(self, *rest: str) -> list[str]:
        return [*rest, "--workspace", str(self.workspace)]

    def assert_one_line_error(self, code: int, err: str) -> None:
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)
        lines = [ln for ln in err.splitlines() if ln.startswith("error: ")]
        self.assertEqual(len(lines), 1, err)

    def test_database_locked_is_one_line(self) -> None:
        locked = sqlite3.OperationalError("database is locked")
        for cmd in (["next"], ["settings"], ["add-person", "--name", "Test Person"]):
            with self.subTest(cmd=cmd), mock.patch.object(ryd, "connect", side_effect=locked):
                code, _, err = run(self.ws(*cmd))
                self.assert_one_line_error(code, err)
                self.assertIn("database is locked", err)

    def test_corrupt_database_is_one_line(self) -> None:
        bad = Path(self.tmp.name) / "corrupt"
        bad.mkdir()
        (bad / "takedown.db").write_bytes(bytes(range(256)) * 12)
        code, _, err = run(["recap", "--workspace", str(bad)])
        self.assert_one_line_error(code, err)
        self.assertIn("not a database", err)

    def test_init_on_a_file_is_one_line(self) -> None:
        target = Path(self.tmp.name) / "afile"
        target.write_text("x")
        code, _, err = run(["init", "--workspace", str(target)])
        self.assert_one_line_error(code, err)

    def test_export_out_directory_is_one_line(self) -> None:
        code, _, err = run(self.ws("export", "--out", str(self.workspace / "exports")))
        self.assert_one_line_error(code, err)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root ignores file permissions")
    def test_read_only_workspace_is_one_line(self) -> None:
        for path in (self.workspace / "exports", self.workspace, self.db):
            os.chmod(path, 0o500 if path.is_dir() else 0o400)
        try:
            code, _, err = run(self.ws("export"))
            self.assert_one_line_error(code, err)
            code, _, err = run(self.ws("add-person", "--name", "Test Person"))
            self.assert_one_line_error(code, err)
        finally:
            os.chmod(self.workspace, 0o700)
            os.chmod(self.workspace / "exports", 0o700)
            os.chmod(self.db, 0o600)

    def test_keyboard_interrupt_returns_130(self) -> None:
        with mock.patch.object(ryd, "cmd_recap", side_effect=KeyboardInterrupt):
            code, _, err = run(self.ws("recap"))
        self.assertEqual((code, err), (130, ""))

    def test_broken_pipe_exits_quietly(self) -> None:
        with mock.patch.object(ryd, "cmd_recap", side_effect=BrokenPipeError):
            code, out, err = run(self.ws("recap"))
        self.assertEqual((code, out, err), (1, "", ""))

    def test_ryd_debug_reraises_programming_errors(self) -> None:
        bug = sqlite3.OperationalError("no such column: nope")
        with mock.patch.object(ryd, "cmd_recap", side_effect=bug):
            with mock.patch.dict(os.environ, {"RYD_DEBUG": ""}):
                code, _, err = run(self.ws("recap"))
            self.assertEqual(code, 1)
            self.assertIn("no such column", err)
            with mock.patch.dict(os.environ, {"RYD_DEBUG": "1"}):
                with self.assertRaises(sqlite3.OperationalError):
                    run(self.ws("recap"))

    def test_broken_pipe_on_final_flush_exits_quietly(self) -> None:
        class ClosedReader(io.StringIO):
            def flush(self) -> None:
                raise BrokenPipeError(32, "Broken pipe")

        err = io.StringIO()
        with mock.patch.object(ryd, "cmd_recap", return_value=0), \
                contextlib.redirect_stdout(ClosedReader()), contextlib.redirect_stderr(err), \
                warnings.catch_warnings():
            warnings.simplefilter("ignore")
            code = ryd.main(self.ws("recap"))
        self.assertEqual((code, err.getvalue()), (1, ""))

    def test_closed_reader_subprocess_is_quiet(self) -> None:
        script = Path(support.REPO) / "scripts" / "ryd.py"
        proc = subprocess.Popen([sys.executable, str(script), "recap", "--workspace", str(self.workspace)],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        proc.stdout.close()  # the reader (`| true`) is gone before the output is flushed
        err = proc.stderr.read().decode()
        proc.stderr.close()
        code = proc.wait(timeout=30)
        self.assertNotIn("Exception ignored", err)
        self.assertNotEqual(code, 120)

    def test_ascii_stdout_does_not_crash(self) -> None:
        def fake(args):
            print("Broker: \u00c9vil")
            return 0

        raw = io.BytesIO()
        ascii_out = io.TextIOWrapper(raw, encoding="ascii", write_through=True)
        with mock.patch.object(ryd, "cmd_recap", fake), contextlib.redirect_stdout(ascii_out):
            code = ryd.main(self.ws("recap"))
        self.assertEqual(code, 0)
        self.assertEqual(raw.getvalue(), b"Broker: \\xc9vil\n")

    def test_serve_interrupt_closes_server(self) -> None:
        server = mock.MagicMock()
        server.serve_forever.side_effect = KeyboardInterrupt
        with mock.patch.object(ryd, "ThreadingHTTPServer", return_value=server):
            code, _, err = run(self.ws("serve"))
        self.assertEqual(code, 0)
        self.assertNotIn("Traceback", err)
        server.server_close.assert_called_once()

    def test_serve_port_in_use_is_one_line(self) -> None:
        # Alone, main() maps the OSError to exit 1; with the serve() bind-error PR it exits 2 itself.
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(ryd, "ThreadingHTTPServer", side_effect=OSError(98, "Address already in use")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = ryd.main(self.ws("serve"))
            except SystemExit as exc:
                code = exc.code
        self.assertIn(code, (1, 2))
        self.assertNotIn("Traceback", err.getvalue())
        lines = [ln for ln in err.getvalue().splitlines() if re.search(r"Address already in use|Cannot listen on", ln)]
        self.assertEqual(len(lines), 1, err.getvalue())  # one message line (ResourceWarning noise ignored)


if __name__ == "__main__":
    unittest.main()
