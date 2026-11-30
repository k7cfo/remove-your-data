from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("registry_pull", REPO / "scripts" / "registry_pull.py")
assert SPEC and SPEC.loader
registry_pull = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = registry_pull
SPEC.loader.exec_module(registry_pull)


class RegistryTests(unittest.TestCase):
    def test_host_of(self) -> None:
        self.assertEqual(registry_pull.host_of("https://www.Example.com/path"), "example.com")
        self.assertEqual(registry_pull.host_of("privacy@example.org"), "example.org")
        self.assertEqual(registry_pull.host_of("example.net/path"), "example.net")

    def test_hosts_from_csv_uses_url_columns(self) -> None:
        body = "Company,Website,Notes\nOne,https://one.example/path,ignore.example\nTwo,www.two.example,none\n"
        self.assertEqual(registry_pull.hosts_from_csv(body), {"one.example", "two.example"})

    def test_hosts_from_csv_splits_multi_host_cells(self) -> None:
        body = (
            "Company,Website\n"
            '"One","one.example; www.two.example, https://three.example/path"\n'
            '"Two","acculeads.example; https"\n'
            '"Three","an opt out completed from this page will take effect"\n'
        )
        self.assertEqual(
            registry_pull.hosts_from_csv(body),
            {"one.example", "two.example", "three.example", "acculeads.example"},
        )

    def test_host_of_table(self) -> None:
        cases = {
            "N/A": "", "none": "", "TBD": "", "Acme Data LLC": "", "https": "",
            "Example.COM.": "example.com",
            "example.com:8080/x": "example.com",
            "https://example.com:8080/x": "example.com",
            "example.com?x=1": "example.com",
            "example.com#frag": "example.com",
            "https://x.example>": "x.example",
            "https://x.example,": "x.example",
            "user@mail.example": "mail.example",
            "https://Bücher.example": "xn--bcher-kva.example",
            "example.рф": "example.xn--p1ai",
            "xn--e1afmkfd.xn--p1ai": "xn--e1afmkfd.xn--p1ai",
            "-bad.example": "",
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(registry_pull.host_of(raw), want)

    def test_hosts_from_csv_ignores_csv_without_url_column(self) -> None:
        body = "Company,Notes\nOne,visit one.example today\n"
        self.assertEqual(registry_pull.hosts_from_csv(body), set())

    def test_main_fails_when_all_fetches_fail(self) -> None:
        import contextlib, io
        for argv in (["--csv", "nope", "--fallback", "nope"], ["--csv", "nope://x", "--fallback", ""]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(registry_pull.main(argv), 1)

    def test_hosts_in_text(self) -> None:
        with tempfile.TemporaryDirectory(prefix="registry-test-") as tmp:
            path = Path(tmp) / "brokers.md"
            path.write_text("| Broker | https://www.example.com/optout |\nmail privacy@other.example\n", encoding="utf-8")
            self.assertEqual(registry_pull.hosts_in_text(path), {"example.com", "other.example"})


if __name__ == "__main__":
    unittest.main()
