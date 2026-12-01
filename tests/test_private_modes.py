# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Workspace files and directories stay private whatever the umask. Synthetic people only."""
from __future__ import annotations

import contextlib
import io
import os
import stat
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import test_reply
import test_ryd as support

ryd = support.ryd


@unittest.skipUnless(os.name == "posix", "POSIX modes only")
class PrivateModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.old_umask = os.umask(0)
        self.addCleanup(os.umask, self.old_umask)
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-modes-")
        self.addCleanup(self.tmp.cleanup)
        self.top = Path(self.tmp.name) / "a"
        self.ws = self.top / "b" / "ws"

    def cli(self, *argv: str) -> int:
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                return int(ryd.main(list(argv)))
        finally:
            os.umask(0)  # main() tightens the umask; restore the test's own

    def assert_private(self, root: Path) -> int:
        seen = 0
        for dirpath, dirnames, filenames in os.walk(root):
            for name in dirnames + filenames:
                path = Path(dirpath) / name
                mode = stat.S_IMODE(os.lstat(path).st_mode)
                self.assertEqual(mode & 0o077, 0, f"{path} is {oct(mode)}")
                seen += 1
        return seen

    def test_existing_world_readable_dirs_are_tightened_on_rerun(self) -> None:
        self.ws.mkdir(parents=True)
        for name in ("evidence", "exports"):
            (self.ws / name).mkdir()
            os.chmod(self.ws / name, 0o755)
        ryd.init_workspace(self.ws)
        for name in ("evidence", "exports"):
            mode = stat.S_IMODE(os.lstat(self.ws / name).st_mode)
            self.assertEqual(mode, 0o700, name)

    def test_umask_zero_cannot_open_up_the_workspace(self) -> None:
        ws = str(self.ws)
        self.assertEqual(self.cli("init", "--workspace", ws), 0)
        self.assertEqual(self.cli("add-person", "--workspace", ws, "--name", "Sam Example"), 0)
        con = ryd.connect(self.ws / "takedown.db", readonly=False)
        try:
            pid = test_reply._person(con)
            bid = test_reply._broker(con)
            test_reply._listing(con, pid, bid)
            con.commit()
            self.assertEqual(
                self.cli("reply", "--workspace", ws, "--person-id", str(pid),
                         "--broker", "Example Broker", "--text", "We have received your request."),
                0,
            )
            self.assertEqual(self.cli("export", "--workspace", ws), 0)
            # -wal and -shm exist while a connection is open
            self.assertGreaterEqual(self.assert_private(self.top), 6)
        finally:
            con.close()
        self.assert_private(self.top)
        for name in ("evidence", "exports"):
            self.assertEqual(stat.S_IMODE((self.ws / name).stat().st_mode), 0o700)

    def test_init_workspace_alone_is_private_under_umask_zero(self) -> None:
        db = ryd.init_workspace(self.ws)
        con = ryd.connect(db, readonly=False)
        try:
            test_reply._person(con)
            con.commit()
            self.assertTrue((self.ws / "takedown.db-wal").exists())
            for suffix in ("", "-wal", "-shm"):
                p = Path(str(db) + suffix)
                self.assertEqual(stat.S_IMODE(p.stat().st_mode) & 0o077, 0, str(p))
        finally:
            con.close()

    def test_main_tightens_the_umask(self) -> None:
        self.cli("init", "--workspace", str(self.ws))
        # cli() restores umask 0 afterwards, so probe inside a patched dispatch
        seen: list[int] = []
        real = ryd.cmd_init
        def spy(args):
            cur = os.umask(0)
            os.umask(cur)
            seen.append(cur)
            return real(args)
        with unittest.mock.patch.object(ryd, "cmd_init", spy):
            self.cli("init", "--workspace", str(self.ws))
        self.assertEqual(seen, [0o077])


if __name__ == "__main__":
    unittest.main()
