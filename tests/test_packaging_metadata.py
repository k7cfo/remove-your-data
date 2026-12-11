# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""pyproject.toml must describe a buildable, installable project (no network, no build backend)."""
from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    tomllib = None


@unittest.skipIf(tomllib is None, "tomllib needs Python 3.11+")
class PackagingMetadataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_build_system_declared(self) -> None:
        bs = self.cfg.get("build-system", {})
        self.assertTrue(bs.get("requires"))
        self.assertTrue(bs.get("build-backend"))

    def test_entry_point_resolves_to_main(self) -> None:
        target = self.cfg["project"]["scripts"]["ryd"]
        module, _, func = target.partition(":")
        path = ROOT.joinpath(*module.split(".")).with_suffix(".py")
        self.assertTrue(path.is_file(), path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.assertIn(func, names)

    def wheel(self) -> dict:
        return self.cfg["tool"]["hatch"]["build"]["targets"]["wheel"]

    def test_only_include_sources_exist(self) -> None:
        inc = self.wheel()["only-include"]
        self.assertIsInstance(inc, list)
        for src in inc:
            self.assertTrue((ROOT / src).exists(), src)
        # data files the code reads via Path(__file__)/.. ship at the same relative path
        for needed in ("scripts", "laws/packs", "laws/templates", "laws/schema.json", "templates", "references"):
            self.assertIn(needed, inc)

    def test_wheel_does_not_force_include(self) -> None:
        # force-include ignores .gitignore, so a local takedown.db, leftovers.md or evidence
        # file inside scripts/, references/ or laws/packs/ would ship in the wheel.
        wheel = self.wheel()
        self.assertFalse("only-include" in wheel and "force-include" in wheel)
        self.assertNotIn("force-include", wheel)

    def test_sdist_and_gitignore_exclude_local_tooling_state(self) -> None:
        sdist_excl = set(self.cfg["tool"]["hatch"]["build"]["targets"]["sdist"].get("exclude", []))
        for item in (".wrangler", "uv.lock"):
            self.assertIn(item, sdist_excl)
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".wrangler/", gitignore)
        self.assertIn("uv.lock", gitignore)


if __name__ == "__main__":
    unittest.main()
