# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""--out safety: ledger protection, symlinks, private directories, report --out."""

from __future__ import annotations

import contextlib
import io
import os
import stat
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_ryd as support  # noqa: E402

ryd = support.ryd


def run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ryd.main(argv)
    return code, out.getvalue(), err.getvalue()


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class OutPathSafetyTests(support.WorkspaceCase):
    def ledger_state(self) -> tuple:
        with ryd.connect(self.db, readonly=True) as con:
            names = tuple(r[0] for r in con.execute("SELECT name FROM sqlite_master ORDER BY name"))
            ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        return names, ok

    def ws(self, *rest: str) -> list[str]:
        return [*rest, "--workspace", str(self.workspace)]

    def test_out_cannot_replace_ledger_or_sidecars(self) -> None:
        # The ledger runs in WAL mode, so the main file legitimately changes when a
        # checkpoint happens; compare what is stored, not the raw bytes.
        before = self.ledger_state()
        for cmd in (["export-csv"], ["export"], ["report", "--image"], ["report", "--text"]):
            for name in ("takedown.db", "takedown.db-wal", "takedown.db-shm", "takedown.db-journal"):
                with self.subTest(cmd=cmd, name=name):
                    code, _, err = run(self.ws(*cmd) + ["--out", str(self.workspace / name)])
                    self.assertEqual(code, 1)
                    self.assertIn("ledger", err)
        self.assertEqual(self.ledger_state(), before)
        self.assertTrue(self.db.read_bytes().startswith(b"SQLite format 3\x00"))
        code, _, _ = run(self.ws("recap"))
        self.assertEqual(code, 0)

    def test_out_via_dotdot_or_symlink_to_ledger_is_refused(self) -> None:
        link = self.workspace / "alias.csv"
        link.symlink_to(self.db)
        for out in (self.workspace / "exports" / ".." / "takedown.db", link):
            with self.subTest(out=str(out)):
                code, _, _ = run(self.ws("export-csv", "--out", str(out)))
                self.assertEqual(code, 1)
        self.assertEqual(run(self.ws("recap"))[0], 0)

    def test_out_directory_is_refused(self) -> None:
        for cmd in (["export"], ["export-csv"], ["report", "--image"]):
            with self.subTest(cmd=cmd):
                code, _, err = run(self.ws(*cmd) + ["--out", str(self.workspace / "exports")])
                self.assertEqual(code, 1)
                self.assertIn("directory", err)

    def test_symlinked_output_is_not_followed(self) -> None:
        victim = Path(self.tmp.name) / "victim.txt"
        victim.write_text("keep me")
        os.chmod(victim, 0o644)
        link = self.workspace / "exports" / "report.html"
        link.symlink_to(victim)
        code, _, err = run(self.ws("export"))
        self.assertEqual(code, 1)
        self.assertIn("symlink", err)
        self.assertEqual(victim.read_text(), "keep me")
        self.assertEqual(mode(victim), 0o644)

    def test_new_directories_are_private_existing_ones_untouched(self) -> None:
        base = Path(self.tmp.name) / "outer"
        base.mkdir()
        os.chmod(base, 0o755)
        old = os.umask(0o022)
        try:
            code, _, _ = run(self.ws("export-csv", "--out", str(base / "a" / "b" / "log.csv")))
        finally:
            os.umask(old)
        self.assertEqual(code, 0)
        self.assertEqual(mode(base), 0o755)
        self.assertEqual(mode(base / "a"), 0o700)
        self.assertEqual(mode(base / "a" / "b"), 0o700)
        self.assertEqual(mode(base / "a" / "b" / "log.csv"), 0o600)

    def test_exports_dir_recreated_private(self) -> None:
        (self.workspace / "exports").rmdir()
        old = os.umask(0o022)
        try:
            code, _, _ = run(self.ws("export"))
        finally:
            os.umask(old)
        self.assertEqual(code, 0)
        self.assertEqual(mode(self.workspace / "exports"), 0o700)

    def test_report_out_writes_text_formats(self) -> None:
        for flag, needle in (("--md", ""), ("--text", ""), ("--json", "{")):
            with self.subTest(flag=flag):
                out = Path(self.tmp.name) / f"report{flag}.out"
                code, stdout, _ = run(self.ws("report", flag, "--out", str(out)))
                self.assertEqual(code, 0)
                self.assertEqual(stdout.strip(), str(out))
                body = out.read_text(encoding="utf-8")
                self.assertTrue(body.strip())
                self.assertIn(needle, body)
                self.assertEqual(mode(out), 0o600)

    def test_report_without_out_still_prints(self) -> None:
        code, stdout, _ = run(self.ws("report", "--text"))
        self.assertEqual(code, 0)
        self.assertTrue(stdout.strip())

    def test_law_request_refused_out_records_nothing(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            con.commit()
        argv = self.ws("law-request", "--person-id", str(pid), "--controller", "Acme",
                       "--out", str(self.db))
        for _ in range(2):
            code, _, err = run(argv)
            self.assertEqual(code, 1)
            self.assertIn("error:", err)
            self.assertIn("ledger", err)
        with ryd.connect(self.db, readonly=True) as con:
            n = con.execute("SELECT COUNT(*) FROM privacy_request").fetchone()[0]
        self.assertEqual(n, 0)

    def test_law_request_symlinked_out_is_refused_before_anything_is_recorded(self) -> None:
        with self.connect() as con:
            pid = support.add_primary(con)
            con.commit()
        victim = Path(self.tmp.name) / "victim.txt"
        victim.write_text("keep me")
        link = self.workspace / "exports" / "req.txt"
        link.symlink_to(victim)
        argv = self.ws("law-request", "--person-id", str(pid), "--controller", "Acme", "--out", str(link))
        for _ in range(2):  # a retry must not add a second request either
            code, _, err = run(argv)
            self.assertEqual(code, 1)
            self.assertIn("symlink", err)
        with ryd.connect(self.db, readonly=True) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM privacy_request").fetchone()[0], 0)
        self.assertEqual(victim.read_text(), "keep me")

    def test_check_out_path_refuses_any_symlink(self) -> None:
        for target in (Path(os.devnull), Path(self.tmp.name) / "missing.txt"):
            with self.subTest(target=str(target)):
                link = Path(self.tmp.name) / f"link-{target.name}"
                link.symlink_to(target)
                with self.assertRaisesRegex(ValueError, "symlink"):
                    ryd.check_out_path(link, self.workspace)

    def test_dotdot_out_does_not_chmod_an_existing_directory(self) -> None:
        base = Path(self.tmp.name) / "parent"
        base.mkdir()
        os.chmod(base, 0o755)
        old = os.umask(0o022)
        try:
            code, _, err = run(self.ws("export", "--out", str(base / "newdir" / ".." / "report.html")))
        finally:
            os.umask(old)
        self.assertEqual(code, 0, err)
        self.assertEqual(mode(base), 0o755)
        self.assertEqual(mode(base / "report.html"), 0o600)
        self.assertEqual(mode(base / "newdir"), 0o700)

    def test_report_image_error_wording(self) -> None:
        # ValueError from check_out_path keeps "error:"; an OSError on the write says "cannot write <path>".
        code, _, err = run(self.ws("report", "--image", "--backend", "stdlib")
                           + ["--out", str(self.workspace / "takedown.db")])
        self.assertEqual(code, 1)
        self.assertIn("error:", err)
        blocker = Path(self.tmp.name) / "blocker"
        blocker.write_text("x")
        bad = blocker / "card.png"  # parent is a file -> OSError on write
        code, _, err = run(self.ws("report", "--image", "--backend", "stdlib") + ["--out", str(bad)])
        self.assertEqual(code, 1)
        self.assertIn(f"cannot write {bad}", err)
        self.assertNotIn("error:", err)


if __name__ == "__main__":
    unittest.main()
