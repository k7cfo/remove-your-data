# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Wave 4d tests: package imports, expanded broker scan_pack, and playbook/CI alignment."""
from __future__ import annotations

import subprocess
import sys
import unittest

import test_ryd as support

ryd = support.ryd
REPO = support.REPO


class PackagingAndPlaybookTests(unittest.TestCase):
    def test_package_style_imports_work_without_scripts_on_sys_path(self) -> None:
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import scripts.ryd, scripts.ryd_reply, scripts.ryd_laws, scripts.ryd_report, scripts.registry_pull; "
                "assert hasattr(scripts.ryd_reply._laws(), 'load_packs')",
            ],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_scan_pack_includes_active_high_hit_brokers(self) -> None:
        queries = ryd.scan_pack([{"kind": "name", "value": "Jordan Example", "scan": 1}])
        joined = "\n".join(queries)
        for domain in (
            "fastbackgroundcheck.com",
            "cyberbackgroundchecks.com",
            "familytreenow.com",
            "truthfinder.com",
            "instantcheckmate.com",
            "ussearch.com",
        ):
            self.assertIn(f"site:{domain}", joined)

    def test_playbook_templates_and_qa_workflow_alignment(self) -> None:
        skill = (REPO / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("AND deceased=0 AND consent_basis != 'unconfirmed' AND intake_complete=1", skill)
        self.assertIn("2028-01-01", skill)
        self.assertIn("--deceased", skill)

        paper = (REPO / "templates" / "paper-log.md").read_text(encoding="utf-8")
        self.assertIn("| person | broker | url |", paper)
        self.assertIn("deceased", paper)

        qa = (REPO / ".github" / "workflows" / "qa.yml").read_text(encoding="utf-8")
        self.assertIn("for route in report roster settings landscape", qa)
        self.assertIn("Privacy landscape", qa)
        self.assertIn("scripts.ryd_reply._laws()", qa)


if __name__ == "__main__":
    unittest.main()
