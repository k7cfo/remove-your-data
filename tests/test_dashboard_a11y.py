# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Dashboard text contrast (WCAG AA), focus outline and button/nav labels. Synthetic data only."""
from __future__ import annotations

import colorsys
import re
import unittest
from html.parser import HTMLParser

import test_ryd as support

ryd = support.ryd
CSS = (support.REPO / "scripts" / "dashboard.css").read_text(encoding="utf-8")
LANDSCAPE = (support.REPO / "scripts" / "landscape.html").read_text(encoding="utf-8")

# Text tokens (and the badges that use them) against every surface they sit on.
TEXT_TOKENS = ("--ink", "--muted", "--faint", "--blocked", "--pending", "--warn", "--gone", "--bad", "--interactive")
BACKGROUNDS = ("--bg", "--bg-elev", "--surface-raised")
AA = 4.5


def parse_tokens(css: str) -> dict[str, str]:
    root = re.search(r":root\s*\{(.*?)\n\}", css, re.S)
    assert root, "no :root block"
    return dict(re.findall(r"(--[\w-]+)\s*:\s*([^;]+);", root.group(1)))


def resolve(tokens: dict[str, str], name: str, mode: int) -> str:
    value = tokens[name].strip()
    for _ in range(10):
        ref = re.fullmatch(r"var\((--[\w-]+)\)", value)
        if not ref:
            break
        value = tokens[ref.group(1)].strip()
    pair = re.fullmatch(r"light-dark\(\s*(#[0-9a-fA-F]{6})\s*,\s*(#[0-9a-fA-F]{6})\s*\)", value)
    if pair:
        return pair.group(1 + mode)
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", value), f"{name}: unresolved {value!r}"
    return value


def luminance(color: str) -> float:
    chans = []
    for i in (1, 3, 5):
        c = int(color[i:i + 2], 16) / 255
        chans.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    return 0.2126 * chans[0] + 0.7152 * chans[1] + 0.0722 * chans[2]


def ratio(a: str, b: str) -> float:
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def hue(color: str) -> float:
    r, g, b = (int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return colorsys.rgb_to_hsv(r, g, b)[0] * 360


class ContrastTests(unittest.TestCase):
    def test_formula_known_values(self) -> None:
        self.assertAlmostEqual(ratio("#000000", "#ffffff"), 21.0, places=1)
        self.assertAlmostEqual(ratio("#999999", "#ffffff"), 2.85, places=1)

    def test_text_tokens_meet_aa_on_every_surface(self) -> None:
        tokens = parse_tokens(CSS)
        for mode, label in ((0, "light"), (1, "dark")):
            for text in TEXT_TOKENS:
                for bg in BACKGROUNDS:
                    with self.subTest(mode=label, text=text, bg=bg):
                        fg, back = resolve(tokens, text, mode), resolve(tokens, bg, mode)
                        self.assertGreaterEqual(ratio(fg, back), AA, f"{text} {fg} on {bg} {back}")

    def test_accent_text_meets_aa(self) -> None:
        tokens = parse_tokens(CSS)
        for mode in (0, 1):
            for bg in BACKGROUNDS:
                self.assertGreaterEqual(
                    ratio(resolve(tokens, "--accent-text", mode), resolve(tokens, bg, mode)), AA
                )
        for rule in (r"\.chip\.sample\s*\{[^}]*color:\s*var\(--accent-text\)",
                     r"\.callout strong\s*\{[^}]*color:\s*var\(--accent-text\)"):
            self.assertRegex(CSS, rule)

    def test_callout_text_meets_aa_on_the_tinted_surface(self) -> None:
        tokens = parse_tokens(CSS)
        tint = re.fullmatch(r"rgba\(\s*(\d+),\s*(\d+),\s*(\d+),\s*([\d.]+)\s*\)",
                            tokens["--accent-subtle"].strip())
        self.assertTrue(tint, tokens["--accent-subtle"])
        *rgb, alpha = (float(v) for v in tint.groups())
        # Callout text colours come from the rules themselves, not an assumed token.
        strong = re.search(r"\.callout strong\s*\{[^}]*color:\s*var\((--[\w-]+)\)", CSS)
        span = re.search(r"\.callout span\s*\{[^}]*color:\s*var\((--[\w-]+)\)", CSS)
        self.assertTrue(strong and span)
        for mode, label in ((0, "light"), (1, "dark")):
            for bg in BACKGROUNDS:
                base = resolve(tokens, bg, mode)
                mixed = "#" + "".join(
                    f"{round(c * alpha + int(base[1 + 2 * i:3 + 2 * i], 16) * (1 - alpha)):02x}"
                    for i, c in enumerate(rgb))
                for rule in (strong, span):
                    with self.subTest(mode=label, bg=bg, token=rule.group(1)):
                        fg = resolve(tokens, rule.group(1), mode)
                        self.assertGreaterEqual(ratio(fg, mixed), AA, f"{fg} on callout tint {mixed}")

    def test_skipped_person_label_meets_aa(self) -> None:
        # .who.skip em: the relationship label on a skipped person, after any .who.skip opacity.
        tokens = parse_tokens(CSS)
        skip = re.search(r"\.who\.skip\s*\{([^}]*)\}", CSS)
        self.assertTrue(skip)
        alpha = float(re.search(r"opacity:\s*([\d.]+)", skip.group(1)).group(1)) if "opacity" in skip.group(1) else 1.0
        em = re.search(r"\.who\.skip em\s*\{[^}]*color:\s*var\((--[\w-]+)\)", CSS) or \
            re.search(r"\.who em\s*\{[^}]*color:\s*var\((--[\w-]+)\)", CSS)
        self.assertTrue(em)
        for mode, label in ((0, "light"), (1, "dark")):
            for bg in BACKGROUNDS:
                base = resolve(tokens, bg, mode)
                fg = resolve(tokens, em.group(1), mode)
                seen = "#" + "".join(
                    f"{round(int(fg[1 + 2 * i:3 + 2 * i], 16) * alpha + int(base[1 + 2 * i:3 + 2 * i], 16) * (1 - alpha)):02x}"
                    for i in range(3))
                with self.subTest(mode=label, bg=bg):
                    self.assertGreaterEqual(ratio(seen, base), AA, f".who.skip em {seen} on {bg} {base}")

    def test_blocked_is_a_distinct_hue_from_pending(self) -> None:
        tokens = parse_tokens(CSS)
        for mode in (0, 1):
            diff = abs(hue(resolve(tokens, "--blocked", mode)) - hue(resolve(tokens, "--pending", mode)))
            self.assertGreater(min(diff, 360 - diff), 30)

    def test_focus_visible_outline(self) -> None:
        self.assertRegex(CSS, r":focus-visible\s*\{[^}]*outline:\s*2px solid")
        self.assertNotRegex(CSS, r"outline:\s*(none|0)\b")

    def test_ident_ellipsis_has_nowrap(self) -> None:
        rule = re.search(r"\.ident span\s*\{([^}]*)\}", CSS)
        self.assertTrue(rule)
        self.assertIn("text-overflow: ellipsis", rule.group(1))
        self.assertIn("white-space: nowrap", rule.group(1))


class NavCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.navs: list[dict[str, str | None]] = []
        self.buttons: list[dict[str, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "nav":
            self.navs.append(dict(attrs))
        elif tag == "button":
            self.buttons.append(dict(attrs))


class MarkupTests(support.WorkspaceCase):
    def page(self, which: str, *, with_ident: bool = False) -> str:
        with self.connect() as con:
            pid = support.add_primary(con, name="Sam Example")
            if with_ident:
                ryd.add_identifier(con, pid, "email", "sam.example@example.invalid")
            con.commit()
            report = ryd.load_report(con, pid)
        return getattr(ryd, which)(report)

    def test_every_nav_is_labelled(self) -> None:
        for which in ("render_roster", "render_settings", "render_landscape"):
            with self.subTest(page=which):
                parser = NavCollector()
                parser.feed(self.page(which))
                self.assertTrue(parser.navs)
                for nav in parser.navs:
                    self.assertTrue(nav.get("aria-label"), nav)

    def test_dashboard_navs_are_labelled(self) -> None:
        with self.connect() as con:
            support.add_primary(con, name="Sam Example")
            con.commit()
            report = ryd.load_report(con, None)
        parser = NavCollector()
        parser.feed(ryd.render_html(report, live=False))
        self.assertTrue(parser.navs)
        self.assertTrue(all(nav.get("aria-label") for nav in parser.navs))

    def test_roster_buttons_name_their_identifier(self) -> None:
        parser = NavCollector()
        parser.feed(self.page("render_roster", with_ident=True))
        labels = [b.get("aria-label") for b in parser.buttons if b.get("aria-label")]
        self.assertIn("scanning: sam.example@example.invalid", labels)
        self.assertIn("remove: sam.example@example.invalid", labels)
        self.assertEqual(len(labels), len(set(labels)))

    def test_play_button_has_a_static_label_and_toggles_pressed_only(self) -> None:
        label = re.search(r'id="landscape-play" type="button" aria-label="([^"]+)" aria-pressed="false"', LANDSCAPE)
        self.assertTrue(label)
        self.assertNotIn("play.setAttribute('aria-label'", LANDSCAPE)
        self.assertEqual(LANDSCAPE.count("play.setAttribute('aria-pressed'"), 2)
        # Label in name (WCAG 2.5.3): every word the button shows is in its static accessible name.
        shown = set(re.findall(r"play\.textContent = '([^']+)'", LANDSCAPE))
        shown.add(re.search(r'id="landscape-play"[^>]*>([^<]+)<', LANDSCAPE).group(1))
        self.assertEqual(shown, {"Play", "Pause"})
        for word in shown:
            self.assertIn(word.lower(), label.group(1).lower())


if __name__ == "__main__":
    unittest.main()
