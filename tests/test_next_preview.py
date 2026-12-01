# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import contextlib
import datetime as dt
import io
import unittest
from unittest import mock

import test_ryd as support


ryd = support.ryd


class NextPreviewTests(support.WorkspaceCase):
    def cli(self, *argv: str) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ryd.main(list(argv))
        return code, out.getvalue() + err.getvalue()

    def setUp(self) -> None:
        super().setUp()
        with self.connect() as con:
            self.pid = support.add_primary(con)
            con.commit()
        ws = str(self.workspace)
        self.cli("attest-residency", "--workspace", ws, "--person-id", str(self.pid), "--region", "CA", "--confirm")
        code, out = self.cli("reply", "--workspace", ws, "--person-id", str(self.pid), "--broker", "Acme",
                             "--filed", "--received", "2026-11-30", "--on", "2026-11-30")
        self.assertEqual(code, 0, out)

    def state(self) -> tuple:
        with self.connect(readonly=True) as con:
            return (
                [tuple(r) for r in con.execute("SELECT id, draft_kind, draft_status, silence_rung FROM broker_case")],
                con.execute("SELECT COUNT(*) FROM action_log").fetchone()[0],
            )

    def test_future_on_previews_without_writing(self) -> None:
        ws = str(self.workspace)
        before = self.state()
        code, out = self.cli("next", "--workspace", ws, "--person-id", str(self.pid), "--on", "2027-01-20")
        self.assertEqual(code, 0, out)
        self.assertIn("1 overdue", out)
        self.assertIn("preview as of 2027-01-20: nothing saved", out)
        self.assertEqual(self.state(), before)
        code, out = self.cli("mark-sent", "--workspace", ws, "--case-id", "1")
        self.assertNotEqual(code, 0, out)
        self.assertIn("no draft is awaiting approval", out)

    def test_omitted_on_always_persists_even_if_default_date_is_not_utc_today(self) -> None:
        # Simulate a default "today" (e.g. the local date) that differs from the UTC date:
        # the first default_today() call (the default date) is one day behind every later call.
        # Patching default_today (the single seam) works whichever clock it is built on.
        real = ryd._reply_module()
        calls = {"n": 0}

        def fake_default_today() -> dt.date:
            calls["n"] += 1
            return dt.date(2027, 1, 20 if calls["n"] == 1 else 21)

        ws = str(self.workspace)
        with mock.patch.object(real, "default_today", fake_default_today):
            code, out = self.cli("next", "--workspace", ws, "--person-id", str(self.pid))
        self.assertEqual(code, 0, out)
        self.assertNotIn("nothing saved", out)
        code, out = self.cli("mark-sent", "--workspace", ws, "--case-id", "1")
        self.assertEqual(code, 0, out)

    def test_default_today_is_the_single_source_of_today(self) -> None:
        # Changing default_today() (e.g. to the local date) alone moves both the default and the
        # persist-vs-preview decision.
        real = ryd._reply_module()
        ws = str(self.workspace)
        with mock.patch.object(real, "default_today", return_value=dt.date(2027, 1, 20)):
            code, out = self.cli("next", "--workspace", ws, "--person-id", str(self.pid), "--on", "2027-01-20")
            self.assertEqual(code, 0, out)
            self.assertNotIn("nothing saved", out)
            code, out = self.cli("next", "--workspace", ws, "--person-id", str(self.pid), "--on", "2027-01-21")
            self.assertIn("nothing saved", out)

    def test_on_the_local_date_persists_when_utc_is_already_tomorrow(self) -> None:
        # 16:35 in Los Angeles on 2026-11-30 is 00:35 UTC on 2026-12-01. The person's today is
        # the local date, so `next --on 2026-11-30` must save its drafts for mark-sent.
        real = ryd._reply_module()
        ws = str(self.workspace)
        code, out = self.cli("reply", "--workspace", ws, "--person-id", str(self.pid), "--broker", "Beta",
                             "--filed", "--received", "2026-10-01", "--on", "2026-10-01")
        self.assertEqual(code, 0, out)

        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):  # type: ignore[override]
                if tz is None:
                    return cls(2026, 11, 30, 16, 35)
                return cls(2026, 12, 1, 0, 35, tzinfo=dt.timezone.utc).astimezone(tz)

        with mock.patch.object(real, "datetime", Clock):
            self.assertEqual(real.default_today(), dt.date(2026, 11, 30))
            code, out = self.cli("next", "--workspace", ws, "--person-id", str(self.pid), "--on", "2026-11-30")
            self.assertEqual(code, 0, out)
            self.assertNotIn("nothing saved", out)
            self.assertIn("follow up draft awaiting approval", out)
            code, out = self.cli("mark-sent", "--workspace", ws, "--case-id", "2")
        self.assertEqual(code, 0, out)


if __name__ == "__main__":
    unittest.main()
