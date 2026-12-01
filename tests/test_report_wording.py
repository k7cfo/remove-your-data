# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Report wording: one human_delta, no truncating day math, clocks vs cases labelled."""
from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import test_ryd as support  # noqa: E402
import ryd_report as rr  # noqa: E402

ryd = support.ryd
NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)


def at(**delta: int) -> str:
    return (NOW + timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


class HumanDeltaTests(unittest.TestCase):
    def test_47_hours_is_not_one_day(self) -> None:
        self.assertEqual(rr.human_delta(at(hours=47), NOW), "in 47h")
        self.assertEqual(rr.human_delta(at(hours=-47), NOW), "47h overdue")

    def test_future_rounds_down_never_overstates_time_left(self) -> None:
        # A verify link or legal clock shown as "in 4d" when 3d 1s is left invites a late action.
        self.assertEqual(rr.human_delta(at(minutes=2, seconds=1), NOW), "in 2m")
        self.assertEqual(rr.human_delta(at(hours=1, minutes=1), NOW), "in 1h")
        self.assertEqual(rr.human_delta(at(hours=72, seconds=1), NOW), "in 3d")
        self.assertEqual(rr.human_delta(at(hours=73), NOW), "in 3d")
        self.assertEqual(rr.human_delta(at(hours=70, minutes=1), NOW), "in 70h")
        self.assertEqual(rr.human_delta(at(hours=71, minutes=59), NOW), "in 71h")
        self.assertEqual(rr.human_delta(at(days=3), NOW), "in 3d")

    def test_past_always_says_overdue(self) -> None:
        for delta in ({"seconds": -5}, {"minutes": -10}, {"hours": -5}, {"days": -9}):
            self.assertIn("overdue", rr.human_delta(at(**delta), NOW))
        self.assertEqual(rr.human_delta(at(days=-9), NOW), "9d overdue")

    def test_now_and_missing(self) -> None:
        self.assertEqual(rr.human_delta(at(seconds=30), NOW), "now")
        self.assertEqual(rr.human_delta(None, NOW), "-")

    def test_dashboard_copy_is_the_same_function_output(self) -> None:
        offsets = (-9 * 86400, -47 * 3600, -3600, -60, -5, 0, 5, 60, 3600, 47 * 3600, 73 * 3600, 9 * 86400)
        for secs in offsets:
            iso = at(seconds=secs)
            self.assertEqual(ryd.human_delta(iso, NOW), rr.human_delta(iso, NOW), secs)


class LabelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "ws"
        db = ryd.init_workspace(self.ws)
        with ryd.connect(db, readonly=False) as con:
            ryd.seed_demo(con)
            con.commit()
        with ryd.connect(db, readonly=True) as con:
            self.report = ryd.load_report(con, None)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_recap_labels_cases_and_clocks(self) -> None:
        model = rr.card_model(self.report)
        recap = rr.render_recap(self.report, model)
        self.assertIn("overdue cases", recap)
        self.assertNotIn("overdue, ", recap.replace("overdue cases, ", ""))
        if self.report.get("overdue"):
            self.assertIn("OVERDUE CLOCKS (", recap)

    def test_one_overdue_case_is_singular(self) -> None:
        for n, want in ((0, "0 overdue cases"), (1, "1 overdue case,"), (2, "2 overdue cases")):
            model = {"next_counts": {"needs_you": 0, "waiting": 0, "overdue": n, "gone": 0}}
            with self.subTest(n=n):
                self.assertIn(want, rr._next_sentence(model))
        self.assertNotIn("1 overdue cases", rr._next_sentence({"next_counts": {"overdue": 1}}))
        report = dict(self.report, queue={"counts": {"overdue": 1}, "groups": {}})
        self.assertIn("1 overdue case ·", ryd._next_html(report))
        self.assertNotIn("1 overdue cases", ryd._next_html(report))

    def test_dashboard_panel_is_not_legal_only(self) -> None:
        html = ryd.render_html(self.report, live=False)
        self.assertIn('<p class="eyebrow">Next clock</p>', html)
        self.assertNotIn("Next legal clock", html)
        self.assertIn("overdue cases", html)


if __name__ == "__main__":
    unittest.main()
