# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Synthetic-data tests for the chat-first report/recap/PNG card. Never contacts a broker."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import struct
import sys
import re
import tempfile
import unittest
import zlib
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
SPEC = importlib.util.spec_from_file_location("ryd", REPO / "scripts" / "ryd.py")
ryd = importlib.util.module_from_spec(SPEC)
sys.modules["ryd"] = ryd
SPEC.loader.exec_module(ryd)
import ryd_report as rr  # noqa: E402

try:
    import PIL  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

PII_STRINGS = ("Jane Q. Public", "Alex", "100 Demo Street", "demo@example.com", "alex.demo",
               "demo-not-real", "optout_demo_1", "wp_demo", "https://", "http://")


def strip_digest(blob: str, digest: str) -> str:
    """Mask only the ledger digest token so random 8-hex hashes never collide with phone needles."""
    blob = blob.replace(f"#{digest}", "#<digest>")
    return re.sub(rf'"digest"\s*:\s*"{re.escape(digest)}"', '"digest": "<digest>"', blob)


def png_info(data: bytes) -> tuple[int, int, bytes]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, w, h = 8, b"", 0, 0
    while pos < len(data):
        n, tag = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + n]
        crc = struct.unpack(">I", data[pos + 8 + n:pos + 12 + n])[0]
        assert crc == zlib.crc32(tag + body) & 0xFFFFFFFF, f"bad crc {tag}"
        if tag == b"IHDR":
            w, h = struct.unpack(">II", body[:8])
        elif tag == b"IDAT":
            idat += body
        pos += 12 + n
    return w, h, zlib.decompress(idat)


class CardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name) / "ws"
        db = ryd.init_workspace(self.ws)
        with ryd.connect(db, readonly=False) as con:
            ryd.seed_demo(con)
            con.commit()
        self.db = db
        with ryd.connect(db, readonly=True) as con:
            self.report = ryd.load_report(con, None)
        self.now = datetime.now(timezone.utc)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = ryd.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_model_rolls_up_worst_status_first(self) -> None:
        m = rr.card_model(self.report, now=self.now)
        order = [v["status"] for v in m["vendors"]]
        self.assertEqual(order, sorted(order, key=rr.ROLLUP_ORDER.index))
        self.assertEqual(m["vendors"][0]["status"], "blocked")
        self.assertEqual(m["total"], sum(m["counts"].values()))
        self.assertEqual(m["who"], "You")

    def test_default_outputs_contain_no_pii_or_urls(self) -> None:
        m = rr.card_model(self.report, now=self.now)
        blobs = [rr.render_md(m), rr.render_text(m), rr.render_json(m), rr.render_recap(self.report, m)]
        for blob in blobs:
            for needle in PII_STRINGS:
                self.assertNotIn(needle, blob, needle)

    def test_names_modes(self) -> None:
        self.assertEqual(rr.card_model(self.report, names="initials")["who"], "JP")
        self.assertEqual(rr.card_model(self.report, names="none")["who"], "Report")

    def test_untrusted_vendor_name_cannot_break_markdown(self) -> None:
        self.report["listings"][0]["broker"] = "Evil | **x** [a](http://e) `rm`\n# h"
        md = rr.render_md(rr.card_model(self.report, now=self.now))
        row = next(l for l in md.splitlines() if "Evil" in l)
        self.assertEqual(row.count("|"), 5)
        self.assertNotIn("http", md)

    def test_contact_details_in_vendor_names_never_reach_any_renderer(self) -> None:
        hostile = [
            "Acme Data jane.doe@gmail.com 916-555-0142 100 Main St",
            "jane.doe@gmail.com",
            "+1 (916) 555-0142",
            "Call 9165550142 now",
        ]
        base = self.report["listings"][0]
        self.report["listings"] = [dict(base, id=200 + i, broker=name) for i, name in enumerate(hostile)]
        self.report["open_clocks"] = []
        m = rr.card_model(self.report, now=self.now)
        png, _ = rr.render_png(m, backend="stdlib")
        png_info(png)
        blobs = [
            strip_digest(b, m["digest"])
            for b in (rr.render_md(m), rr.render_text(m), rr.render_json(m), rr.render_recap(self.report, m))
        ]
        for blob in blobs:
            for needle in ("@", "jane.doe", "gmail", "555", "0142", "9165550142"):
                self.assertNotIn(needle, blob, needle)
        names = {v["vendor"] for v in m["vendors"]}
        self.assertIn("Unknown vendor", names)
        self.assertIn("Acme Data Main St", names)
        self.assertEqual(rr.clean("Vendor 2026"), "Vendor 2026")

    def test_delimited_and_fullwidth_contact_details_are_redacted(self) -> None:
        for raw in (
            "916|555|0142", "916_555_0142", "916*555*0142", "916/555/0142", "916`555`0142",
            "916\u00b7555\u00b70142", "\uff19\uff11\uff16\uff0d\uff15\uff15\uff15\uff0d\uff10\uff11\uff14\uff12",
            "jane\uff20gmail.com", "jane . doe @ gmail . com", "jane.doe @ gmail.com", "jane@gmail.com",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(rr.clean(raw), "Unknown vendor")
        self.assertEqual(rr.clean("Acme 916_555_0142 Data"), "Acme Data")
        self.assertEqual(rr.clean("Acme @ Home"), "Acme Home")

    def test_slash_is_a_delimiter_only_when_it_hides_a_phone(self) -> None:
        for raw, want in (
            ("916/555/0142", "Unknown vendor"),
            ("Acme 916/555/0142 Data", "Acme Data"),
            ("Spokeo Inc./Acme", "Spokeo Inc./Acme"),
            ("AT/T Data", "AT/T Data"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(rr.clean(raw), want)
        self.assertEqual(rr.clean("Vendor 2026"), "Vendor 2026")

    # (raw vendor name, expected clean() output). Every row hides a phone (7+ digits) or an
    # email written with other separators or words; none of it may reach a renderer.
    ADVERSARIAL_CONTACT = (
        ("Acme 916\u2013555\u20130142", "Acme"),               # en dash
        ("Acme 916\u2014555\u20140142", "Acme"),               # em dash
        ("916\u2011555\u20110142", "Unknown vendor"),          # non-breaking hyphen
        ("916\u2010555\u20100142", "Unknown vendor"),          # hyphen
        ("916\u2012555\u20120142", "Unknown vendor"),          # figure dash
        ("916\u2015555\u20150142", "Unknown vendor"),          # horizontal bar
        ("Acme 916\u2212555\u22120142 Data", "Acme Data"),     # minus sign
        ("916,555,0142", "Unknown vendor"),
        ("Acme 916, 555, 0142", "Acme"),
        ("916:555:0142", "Unknown vendor"),
        ("Tel:916-555-0142", "Tel:"),
        ("916~555~0142", "Unknown vendor"),
        ("916 ~ 555 ~ 0142", "Unknown vendor"),
        ("916#555#0142", "Unknown vendor"),
        ("916;555;0142", "Unknown vendor"),
        ("916'555'0142", "Unknown vendor"),
        ("916+555+0142", "Unknown vendor"),
        ("(916) 555\u20130142", "Unknown vendor"),
        ("+1 916.555.0142", "Unknown vendor"),
        ("916\u00a0555\u00a00142", "Unknown vendor"),
        ("Tel9165550142", "Tel"),
        ("jane [at] example [dot] com", "Unknown vendor"),
        ("jane [ at ] example [ dot ] com", "Unknown vendor"),
        ("jane (at) example (dot) com", "Unknown vendor"),
        ("jane(at)example(dot)com", "Unknown vendor"),
        ("jane (AT) example (DOT) com", "Unknown vendor"),
        ("jane{at}example{dot}com", "Unknown vendor"),
        ("jane<at>example<dot>com", "Unknown vendor"),
        ("jane at example dot com", "Unknown vendor"),
        ("jane AT example DOT com", "Unknown vendor"),
        ("jane [at] example.com", "Unknown vendor"),
        ("jane at example.com", "Unknown vendor"),
        ("jane@example dot com", "Unknown vendor"),
        ("jane.doe [at] example [dot] co [dot] uk", "Unknown vendor"),
        ("jane dot doe at example dot com", "Unknown vendor"),
        ("Acme jane [at] example [dot] com Data", "Acme Data"),
        ("Acme jane (at) example (dot) com", "Acme"),
        ("Acme jane at example dot com 916\u2013555\u20130142 Data", "Acme Data"),
        ("jane\uff3bat\uff3dexample\uff3bdot\uff3dcom", "Unknown vendor"),  # fullwidth brackets
        ("916\u2013555\u20130142 / jane [at] example [dot] com", "Unknown vendor"),
    )

    def test_adversarial_phone_and_word_email_separators_are_redacted(self) -> None:
        self.assertEqual(len(self.ADVERSARIAL_CONTACT), 40)
        for raw, want in self.ADVERSARIAL_CONTACT:
            with self.subTest(raw=raw):
                self.assertEqual(rr.clean(raw), want)
        # Earlier follow-up cases stay as they were.
        for raw, want in (
            ("Spokeo Inc./Acme", "Spokeo Inc./Acme"), ("AT/T Data", "AT/T Data"), ("916/555/0142", "Unknown vendor"),
            ("Acme @ Home", "Acme Home"), ("Vendor 2026", "Vendor 2026"), ("Data at Work Inc", "Data at Work Inc"),
            ("Look at Spokeo", "Look at Spokeo"), ("Acme Hours 9-5", "Acme Hours 9-5"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(rr.clean(raw), want)

    def test_huge_vendor_name_is_capped_before_redaction(self) -> None:
        # Uncapped, the redaction regexes take minutes on 200k characters.
        self.assertEqual(rr.clean("a" * 200_000), "a" * 40)
        self.assertEqual(rr.clean("916\u2013555\u20130142 " * 20_000), "Unknown vendor")

    def test_adversarial_contact_never_reaches_md_text_json_or_png(self) -> None:
        base = self.report["listings"][0]
        self.report["listings"] = [
            dict(base, id=500 + i, broker=raw) for i, (raw, _want) in enumerate(self.ADVERSARIAL_CONTACT)
        ]
        self.report["open_clocks"] = []
        m = rr.card_model(self.report, now=self.now)
        png, _ = rr.render_png(m, backend="stdlib")
        png_info(png)
        names = " ".join(v["vendor"] for v in m["vendors"])
        blobs = [
            names,
            *(
                strip_digest(b, m["digest"])
                for b in (rr.render_md(m), rr.render_text(m), rr.render_json(m), rr.render_recap(self.report, m))
            ),
        ]
        for blob in blobs:
            for needle in ("555", "0142", "jane", "example", "[at]", "(at)", " dot "):
                self.assertNotIn(needle, blob, needle)

    def test_contact_redaction_check_ignores_hex_collisions_in_ledger_digest(self) -> None:
        base = self.report["listings"][0]
        self.report["listings"] = [dict(base, id=200, broker="Acme Data 916-555-0142")]
        self.report["open_clocks"] = []
        for colliding_digest in ("6f0142a7", "be665555"):
            with self.subTest(digest=colliding_digest):
                with mock.patch.object(rr, "ledger_digest", return_value=colliding_digest):
                    m = rr.card_model(self.report, now=self.now)
                self.assertEqual(m["digest"], colliding_digest)
                for blob in (rr.render_md(m), rr.render_text(m), rr.render_json(m), rr.render_recap(self.report, m)):
                    cleaned = strip_digest(blob, m["digest"])
                    self.assertNotIn("555", cleaned)
                    self.assertNotIn("0142", cleaned)
                    self.assertIn("0142", strip_digest(blob + " leaked 0142", m["digest"]))
                    self.assertIn("555", strip_digest(blob + " leaked 555", m["digest"]))

    def test_vendor_rolls_up_to_worst_listing_status(self) -> None:
        base = self.report["listings"][0]
        self.report["listings"] = [
            dict(base, id=300, broker="Rollup Co", status="found"),
            dict(base, id=301, broker="Rollup Co", status="gone"),
        ]
        self.report["open_clocks"] = []
        m = rr.card_model(self.report, now=self.now)
        self.assertEqual(len(m["vendors"]), 1)
        self.assertEqual(m["vendors"][0]["status"], "found")
        self.assertEqual(m["vendors"][0]["listings"], 2)

    def test_overdue_boundary_is_due_at_or_before_now(self) -> None:
        base = self.report["listings"][0]
        self.report["listings"] = [dict(base, id=400, broker="Clock Co", status="filed")]
        clock = dict(self.report["open_clocks"][0]) if self.report["open_clocks"] else {"id": 1, "kind": "x"}
        now = datetime(2026, 11, 2, 12, 0, 0, tzinfo=timezone.utc)
        for due, expect in (("2026-11-02T12:00:00Z", True), ("2026-11-02T12:00:01Z", False)):
            self.report["open_clocks"] = [dict(clock, broker="Clock Co", due_at_utc=due)]
            vendor = rr.card_model(self.report, now=now)["vendors"][0]
            self.assertIs(vendor["overdue"], expect, due)

    def test_overflow_rows_are_summarised(self) -> None:
        base = self.report["listings"][0]
        self.report["listings"] = [dict(base, id=100 + i, broker=f"Vendor {i:02d}") for i in range(20)]
        m = rr.card_model(self.report, now=self.now)
        md = rr.render_md(m)
        self.assertIn("+8 more vendors", md)
        self.assertLessEqual(len(md.splitlines()), 4 + rr.MAX_ROWS + 6)

    def test_empty_ledger(self) -> None:
        empty = Path(self.tmp.name) / "empty"
        db = ryd.init_workspace(empty)
        report = ryd.report_from_db(db)
        m = rr.card_model(report, now=self.now)
        self.assertIn("No listings recorded yet", rr.render_md(m))
        self.assertIn("start intake question 1", rr.render_recap(report, m))
        png, _ = rr.render_png(m, backend="stdlib")
        png_info(png)

    def test_stdlib_png_is_valid_and_not_blank(self) -> None:
        m = rr.card_model(self.report, now=self.now)
        png, used = rr.render_png(m, backend="stdlib")
        self.assertEqual(used, "stdlib")
        w, h, raw = png_info(png)
        self.assertEqual(w, 960)
        self.assertEqual(len(raw), h * (1 + w * 3))
        px = {raw[i:i + 3] for i in range(1, len(raw), 997)}
        self.assertGreater(len(px), 4)
        self.assertLess(len(png), 200_000)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_pillow_png_is_valid(self) -> None:
        m = rr.card_model(self.report, now=self.now)
        for theme in ("light", "dark"):
            png, used = rr.render_png(m, theme=theme, backend="pillow")
            self.assertEqual(used, "pillow")
            w, h, _ = png_info(png)
            self.assertEqual(w, 960)

    def test_auto_backend_falls_back_without_pillow(self) -> None:
        m = rr.card_model(self.report, now=self.now)
        with mock.patch.dict(os.environ, {"RYD_NO_PIL": "1"}):
            _, used = rr.render_png(m)
        self.assertEqual(used, "stdlib")
        with mock.patch.dict(sys.modules, {"PIL": None}):
            _, used = rr.render_png(m)
        self.assertEqual(used, "stdlib")

    def test_digest_changes_only_when_ledger_changes(self) -> None:
        d0 = rr.ledger_digest(self.report)
        self.assertEqual(d0, rr.ledger_digest(self.report))
        with ryd.connect(self.db, readonly=False) as con:
            con.execute("UPDATE listing SET status='gone' WHERE status='pending_verify'")
            con.commit()
            report2 = ryd.load_report(con, None)
        self.assertNotEqual(d0, rr.ledger_digest(report2))

    def test_recap_has_rules_and_is_short(self) -> None:
        m = rr.card_model(self.report, now=self.now)
        text = rr.render_recap(self.report, m, now=self.now)
        self.assertIn("not recorded", text)
        self.assertIn("RULES", text)
        self.assertLessEqual(len(text.splitlines()), 30)

    def test_cli_image_md_text_json_recap(self) -> None:
        ws = str(self.ws)
        rc, out, err = self.run_cli("report", "--workspace", ws, "--image", "--backend", "stdlib")
        self.assertEqual(rc, 0)
        path = Path(out.strip())
        self.assertTrue(path.exists())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        png_info(path.read_bytes())
        rc, out, _ = self.run_cli("report", "--workspace", ws)
        self.assertIn("| Vendor | Status |", out)
        rc, out, _ = self.run_cli("report", "--workspace", ws, "--json")
        self.assertEqual(json.loads(out)["schema_version"], 1)
        rc, out, _ = self.run_cli("report", "--workspace", ws, "--text", "--names", "none")
        self.assertTrue(out.isascii())
        rc, out, _ = self.run_cli("recap", "--workspace", ws)
        self.assertTrue(out.startswith("RYD RECAP"))

    def test_cli_missing_workspace_is_clean_error(self) -> None:
        rc, _, err = self.run_cli("recap", "--workspace", str(Path(self.tmp.name) / "nope"))
        self.assertEqual(rc, 1)
        self.assertIn("missing", err)

    def test_recap_does_not_write(self) -> None:
        before = self.db.stat().st_mtime_ns
        wal = Path(str(self.db) + "-wal")
        wal_before = wal.stat().st_size if wal.exists() else 0
        self.run_cli("recap", "--workspace", str(self.ws))
        self.run_cli("report", "--workspace", str(self.ws))
        self.assertEqual(before, self.db.stat().st_mtime_ns)
        self.assertEqual(wal_before, wal.stat().st_size if wal.exists() else 0)


class RecordingCanvas(rr.StdCanvas):
    """StdCanvas that remembers every (text, scale) drawn, so layout can be asserted."""

    def __init__(self, *a: object, **k: object) -> None:
        super().__init__(*a, **k)  # type: ignore[arg-type]
        self.drawn: list[tuple[str, int]] = []

    def text(self, x: int, y: int, s: str, scale: int, color: tuple[int, int, int], **_: object) -> None:
        self.drawn.append((s, scale))
        super().text(x, y, s, scale, color)


class LayoutTests(unittest.TestCase):
    """Card layout regressions on synthetic ledgers (no workspace needed)."""

    NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)
    QUEUE = {"counts": {"needs_you": 5, "waiting": 3, "overdue": 1, "gone": 3}}

    def model(self, counts: dict[str, int] | None = None, brokers: tuple[tuple[str, str], ...] = (),
              clocks: tuple[tuple[str, str], ...] = ()) -> dict:
        report = {
            "listings": [{"id": i, "broker": b, "status": st, "updated_at_utc": "2026-11-01T00:00:00Z"}
                         for i, (b, st) in enumerate(brokers, 1)],
            "open_clocks": [{"id": i, "broker": b, "status": "open", "due_at_utc": d}
                            for i, (b, d) in enumerate(clocks, 1)],
            "counts": counts or {}, "log": [], "person": None, "settings": {}, "queue": self.QUEUE,
        }
        return rr.card_model(report, now=self.NOW)

    def render(self, m: dict) -> tuple[bytes, RecordingCanvas]:
        made: list[RecordingCanvas] = []

        def factory(w: int, h: int, bg: tuple[int, int, int], backend: str = "auto") -> RecordingCanvas:
            made.append(RecordingCanvas(w, h, bg))
            return made[0]

        with mock.patch.object(rr, "make_canvas", factory):
            png, _ = rr.render_png(m, backend="stdlib")
        return png, made[0]

    def test_progress_bar_shows_every_status_inside_the_track(self) -> None:
        counts = {"gone": 1000, "filed": 1, "pending_verify": 1, "pending_drop": 1,
                  "found": 1, "leftover": 1, "blocked": 1}
        png, _ = self.render(self.model(counts))
        w, _, raw = png_info(png)
        y = 40 + 70 + 28 + 24 + 14 + 11  # PAD + title + summary + next + gap, mid-bar
        row = raw[y * (1 + w * 3) + 1:(y + 1) * (1 + w * 3)]
        px = [tuple(row[i * 3:i * 3 + 3]) for i in range(w)]
        for st in ("gone", "filed", "pending_verify", "found", "leftover", "blocked"):
            self.assertIn(rr.STATUS_RGB[st], px, st)
        bar = [i for i, c in enumerate(px) if c in rr.STATUS_RGB.values()]
        self.assertEqual((min(bar), max(bar)), (40, w - 40 - 1))
        self.assertEqual(px[w - 41], rr.STATUS_RGB["blocked"])

    def test_realistic_card_text_is_not_ellipsized(self) -> None:
        m = self.model({"gone": 3, "found": 2, "filed": 4, "leftover": 1, "blocked": 2, "pending_verify": 1})
        _, c = self.render(m)
        self.assertFalse([s for s, _ in c.drawn if s.endswith("...")], c.drawn)
        shown = [s for s, _ in c.drawn]
        # "1 OVERDUE" here, "1 OVERDUE CASES" after the wording PR: accept both
        self.assertTrue(
            any(re.fullmatch(r"WHAT'S NEXT: 5 NEED YOU, 3 WAITING ON A BROKER, 1 OVERDUE( CASES?)?, 3 CONFIRMED GONE\.", x)
                for x in shown), shown)
        # the next-sentence is drawn once (its own line), not also inside the summary
        self.assertEqual(sum("WHAT'S NEXT" in s.upper() for s in shown), 1)

    def test_long_text_is_truncated_with_ellipsis_that_fits(self) -> None:
        brokers = (("Spokeo Public Records Inc", "found"), ("Spokeo Public Records LLC", "found"))
        clocks = (("Spokeo Public Records Inc", "2000-01-01T00:00:00Z"),)
        m = self.model({"found": 2}, brokers, clocks)
        self.assertIn("overdue", m["vendors"][0]["due_in"])
        _, c = self.render(m)
        names = [s for s, _ in c.drawn if s.startswith("Spokeo")]
        self.assertEqual(len(names), 2)
        self.assertTrue(all(n.endswith("...") for n in names))
        for s, sc in c.drawn:
            self.assertLessEqual(c.text_width(s, sc), 960 - 40 + 1, s)

    def test_overdue_days_label_is_not_clipped_mid_word(self) -> None:
        m = self.model({"found": 1}, (("Acme", "found"),), (("Acme", "1990-01-01T00:00:00Z"),))
        self.assertRegex(m["vendors"][0]["due_in"], r"^\d{5}d overdue$")
        _, c = self.render(m)
        self.assertIn(m["vendors"][0]["due_in"], [s for s, _ in c.drawn])

    def test_fit_helper_appends_ellipsis_within_width(self) -> None:
        c = rr.StdCanvas(10, 10, (0, 0, 0))
        self.assertEqual(rr._fit(c, "short", 3, 500), "short")
        out = rr._fit(c, "x" * 60, 3, 200)
        self.assertTrue(out.endswith("..."))
        self.assertLessEqual(c.text_width(out, 3), 200)

    def test_brokers_sharing_a_40_char_prefix_stay_separate(self) -> None:
        a, b = "x" * 45 + "A", "x" * 45 + "B"
        m = self.model({"gone": 1, "filed": 1}, ((a, "gone"), (b, "filed")),
                       ((b, "2026-12-01T00:00:00Z"),))
        self.assertEqual(len(m["vendors"]), 2)
        self.assertEqual(sorted(v["status"] for v in m["vendors"]), ["filed", "gone"])
        self.assertEqual([v["listings"] for v in m["vendors"]], [1, 1])
        due = [v for v in m["vendors"] if v["next_due"]]
        self.assertEqual(len(due), 1)
        self.assertEqual(due[0]["status"], "filed")
        self.assertTrue(all(len(v["vendor"]) <= 40 for v in m["vendors"]))

    def test_text_render_is_ascii_and_aligned(self) -> None:
        m = self.model({"gone": 1, "filed": 1},
                       (("M\u00fcller Daten GmbH", "gone"), ("\u65e5\u672c\u30c7\u30fc\u30bf", "filed")))
        text = rr.render_text(m)
        self.assertTrue(text.isascii())
        self.assertIn("Muller Daten GmbH", text)
        lines = [ln for ln in text.splitlines() if ln.startswith("[")]
        self.assertEqual(len({ln.index(LABEL) for ln in lines for LABEL in ("GONE", "FILED") if LABEL in ln}), 1)

    def test_scheme_less_url_is_not_shown_as_a_vendor(self) -> None:
        for raw in (
            "www.spokeo.com/john-smith/123",
            "spokeo.com/john-smith/123",
            "_https://spokeo.com:443/Jane-Doe",
            "_https://spokeo.com?user=jdoe",
            "spokeo.com:443/Jane-Doe",
            "spokeo.com?id=12345",
            "spokeo.com#JaneDoe",
            "_www.spokeo.com",
            "//spokeo.com:8080/Jane-Doe",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(rr.clean(raw), "")
        m = self.model({"found": 1}, (("www.spokeo.com/john-smith/123", "found"),))
        self.assertEqual(m["vendors"][0]["vendor"], "Unknown vendor")
        self.assertEqual(rr.clean("Spokeo Inc./Acme"), "Spokeo Inc./Acme")
        self.assertEqual(rr.clean("Arrests.org"), "Arrests.org")

    def test_redaction_hardening_against_delimiters_padding_drop_ids_and_recap_fields(self) -> None:
        rep = {
            "person": {"id": 1, "legal_name": "Jane Doe", "relationship": "self", "intake_complete": 1},
            "people": [{"id": 1, "legal_name": "Jane Doe", "relationship": "self"}],
            "identifiers": [
                {"person_id": 1, "kind": "name", "value": "Jane Doe"},
                {"person_id": 1, "kind": "address", "value": "742 Evergreen Terrace, Springfield, IL 62704"},
                {"person_id": 1, "kind": "city", "value": "Springfield"},
            ],
            "listings": [], "open_clocks": [], "log": [], "counts": {},
            "settings": {"cadence_hours": "168\x1b[31m\nINJECT", "anonymity_mode": "dedicated\nEVIL"},
        }
        for obfuscated in (
            "Jane_Doe", "Jane|Doe", "Jane  Doe", "Jane\nDoe", "Jane\x00Doe",
            "\uff2a\uff41\uff4e\uff45 \uff24\uff4f\uff45",
            "742_Evergreen_Terrace", "742  Evergreen  Terrace", "Springfield",
        ):
            with self.subTest(obfuscated=obfuscated):
                self.assertEqual(rr._clean_for_report(obfuscated, rep), "Unknown vendor")
        for email_like in (
            "jane_doe@example.com", "first_middle_last@gmail.com", "jane@my_broker.com",
            "jane_smith@sub_domain.example.com", "jane[at]my_corp.com",
        ):
            with self.subTest(email_like=email_like):
                self.assertEqual(rr.clean(email_like), "Unknown vendor")
        for drop_id in (
            "DROP-1234-5678", "DROP_1234_5678", "DROP-AB-1234",
            "DROP: 123456", "DROP#123456", "DROP--123456", "CADROP123456",
        ):
            with self.subTest(drop_id=drop_id):
                self.assertEqual(rr.clean(drop_id), "Unknown vendor")
        self.assertEqual(rr.clean("CA DROP pending"), "CA DROP pending")
        for padded in (
            " " * 294 + "555-0142",
            "\x00" * 500 + "916-555-0142",
            " " * 288 + "jane at example dot com",
            " " * 292 + "DROP-123456",
        ):
            with self.subTest(padded=padded[:20]):
                self.assertEqual(rr.clean(padded), "Unknown vendor")
        self.assertEqual(rr.clean(" " * 289 + "example.com/jane-doe"), "")
        self.assertEqual(rr._clean_ts("2026-12-11T18:36:04.123Z", 20), "2026-12-11T18:36:04Z")
        self.assertEqual(rr._clean_ts("2026-12-11T18:36:04+00:00", 20), "2026-12-11T18:36:04Z")
        self.assertEqual(rr._clean_ts("2026-12-11 18:36:04+00:00", 20), "2026-12-11 18:36:04Z")
        self.assertEqual(rr._clean_ts("2026-12-11T18:36:04-05:00", 20), "2026-12-11T18:36:04")
        self.assertEqual(rr.person_label({"legal_name": "\x1bJane \x07Doe", "relationship": "self"}, mode="initials"), "JD")
        self.assertEqual(rr.person_label({"legal_name": "|Jane Doe", "relationship": "self"}, mode="initials"), "JD")
        m = rr.card_model(rep, now=self.NOW)
        recap = rr.render_recap(rep, m, now=self.NOW)
        self.assertNotIn("\x1b", recap)
        self.assertNotIn("\nINJECT", recap)
        self.assertNotIn("\nEVIL", recap)


if __name__ == "__main__":
    unittest.main()
