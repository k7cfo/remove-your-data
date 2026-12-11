# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("registry_pull", REPO / "scripts" / "registry_pull.py")
assert SPEC and SPEC.loader
registry_pull = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = registry_pull
SPEC.loader.exec_module(registry_pull)
DEFAULT_SCHEMES = registry_pull.ALLOWED_SCHEMES
DEFAULT_ALLOW_PRIVATE = registry_pull.ALLOW_PRIVATE_HOSTS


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


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # noqa: ANN002
        pass

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/redirect-ftp":
            self.send_response(302)
            self.send_header("Location", "ftp://127.0.0.1/registry.csv")
            self.end_headers()
        elif self.path == "/redirect-loop":
            self.send_response(302)
            self.send_header("Location", "/redirect-loop")
            self.end_headers()
        elif self.path == "/big":
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(40):
                    self.wfile.write(b"x" * 200_000)
            except OSError:
                pass
        elif self.path == "/trickle":
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(50):
                    self.wfile.write(b"a")
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass
        else:
            body = b"Host,Website\nx,https://ok.example/\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


class FetchHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        # The tests talk to a local http server; production only allows https on public IPs.
        patcher = mock.patch.object(registry_pull, "ALLOWED_SCHEMES", ("https", "http"))
        patcher.start()
        self.addCleanup(patcher.stop)
        priv_patcher = mock.patch.object(registry_pull, "ALLOW_PRIVATE_HOSTS", True)
        priv_patcher.start()
        self.addCleanup(priv_patcher.stop)

    def test_default_scheme_policy_is_https_only(self) -> None:
        self.assertEqual(DEFAULT_SCHEMES, ("https",))
        self.assertFalse(DEFAULT_ALLOW_PRIVATE)

    def test_private_loopback_and_metadata_targets_refused_by_default(self) -> None:
        with mock.patch.object(registry_pull, "ALLOW_PRIVATE_HOSTS", False):
            for bad in (
                "https://127.0.0.1/registry.csv",
                "https://[::1]/registry.csv",
                "https://[::ffff:127.0.0.1]/registry.csv",
                "https://169.254.169.254/latest/meta-data/",
                "https://10.0.0.1/registry.csv",
                "https://100.64.0.1/registry.csv",
                "https://192.168.1.1/registry.csv",
                "https://localhost/registry.csv",
                "https://user:pass@cppa.ca.gov/registry.csv",
            ):
                with self.subTest(url=bad), self.assertRaises(ValueError):
                    registry_pull.fetch_csv(bad)
            # DNS resolution to private IP must also be rejected.
            fake_info = [(2, 1, 6, "", ("169.254.169.254", 443))]
            with mock.patch.object(registry_pull.socket, "getaddrinfo", return_value=fake_info):
                with self.assertRaises(ValueError):
                    registry_pull.fetch_csv("https://rebind.example/registry.csv")
            # Redirects to metadata/private targets must be refused by _SafeRedirects.
            handler = registry_pull._SafeRedirects(time.monotonic() + 10.0, 10.0)
            req = registry_pull.urllib.request.Request("https://cppa.ca.gov/registry.csv")
            with self.assertRaises(urllib.error.URLError):
                handler.redirect_request(req, None, 302, "Found", {}, "https://169.254.169.254/latest/meta-data/")

    def test_redirect_loop_capped(self) -> None:
        with self.assertRaises(urllib.error.HTTPError):
            registry_pull.fetch_csv(self.base + "/redirect-loop", deadline_s=5)

    def test_invalid_deadline_refused(self) -> None:
        for bad in (0, -1, float("nan"), float("inf")):
            with self.subTest(deadline=bad), self.assertRaises(ValueError):
                registry_pull.fetch_csv(self.base + "/ok", deadline_s=bad)

    def test_empty_primary_falls_back_to_local_fallback_and_handles_latin1(self) -> None:
        with tempfile.TemporaryDirectory(prefix="registry-test-") as tmp:
            empty = Path(tmp) / "empty.csv"
            empty.write_text("Name,Website\n", encoding="utf-8")
            good = Path(tmp) / "good.csv"
            good.write_bytes(b"Name,Website\nCaf\xe9,https://fallback.example/\n")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = registry_pull.main(["--csv", str(empty), "--fallback", str(good)])
            self.assertEqual(rc, 0, err.getvalue())
            self.assertIn("fallback.example", out.getvalue())

    def test_local_directory_and_oversized_file_refused(self) -> None:
        with tempfile.TemporaryDirectory(prefix="registry-test-") as tmp:
            with self.assertRaises(ValueError):
                registry_pull.read_local_csv(Path(tmp))
            big = Path(tmp) / "big.csv"
            big.write_bytes(b"a" * 200)
            with mock.patch.object(registry_pull, "MAX_BYTES", 100):
                with self.assertRaises(ValueError):
                    registry_pull.read_local_csv(big)

    def test_plain_http_refused_without_the_test_override(self) -> None:
        with mock.patch.object(registry_pull, "ALLOWED_SCHEMES", ("https",)):
            with self.assertRaises(ValueError):
                registry_pull.fetch_csv(self.base + "/ok")

    def test_file_ftp_and_data_urls_refused(self) -> None:
        with tempfile.TemporaryDirectory(prefix="registry-test-") as tmp:
            path = Path(tmp) / "r.csv"
            path.write_text("Host\nx.example\n", encoding="utf-8")
            for url in (path.as_uri(), "ftp://127.0.0.1/r.csv", "data:text/csv,Host%0Ax.example"):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    registry_pull.fetch_csv(url)

    def test_normal_fetch_still_works(self) -> None:
        self.assertIn("ok.example", registry_pull.fetch_csv(self.base + "/ok", deadline_s=5))

    def test_redirect_to_ftp_refused(self) -> None:
        with self.assertRaises(urllib.error.URLError):
            registry_pull.fetch_csv(self.base + "/redirect-ftp", deadline_s=5)

    def test_over_cap_body_raises(self) -> None:
        with mock.patch.object(registry_pull, "MAX_BYTES", 1_000_000):
            with self.assertRaises(ValueError):
                registry_pull.fetch_csv(self.base + "/big", deadline_s=10)

    def test_trickling_body_hits_the_overall_deadline(self) -> None:
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            registry_pull.fetch_csv(self.base + "/trickle", deadline_s=0.5)
        self.assertLess(time.monotonic() - started, 4)

    def test_main_fails_on_a_file_url_without_reading_it(self) -> None:
        with tempfile.TemporaryDirectory(prefix="registry-test-") as tmp:
            path = Path(tmp) / "r.csv"
            path.write_text("Host\nfile-only.example\n", encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = registry_pull.main(["--csv", path.as_uri(), "--fallback", path.as_uri()])
            self.assertNotIn("file-only.example", out.getvalue())
            self.assertIn("# failed", err.getvalue())
            self.assertIn(rc, (0, 1))

    def test_local_path_still_works(self) -> None:
        with tempfile.TemporaryDirectory(prefix="registry-test-") as tmp:
            path = Path(tmp) / "r.csv"
            path.write_text("Website\nlocal-only.example\n", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = registry_pull.main(["--csv", str(path)])
            self.assertEqual(rc, 0)
            self.assertIn("local-only.example", out.getvalue())


class CsvHardeningTests(unittest.TestCase):
    def test_oversized_field_skips_only_that_row(self) -> None:
        body = "Name,Website\nbad," + "a" * 1_200_000 + "\ngood,https://good.example/\n"
        self.assertEqual(registry_pull.hosts_from_csv(body), {"good.example"})

    def test_unbalanced_bracket_cell_is_skipped(self) -> None:
        body = "Name,Website\nbad,http://[x/\ngood,https://good.example/\n"
        self.assertEqual(registry_pull.hosts_from_csv(body), {"good.example"})

    def test_delimiter_is_a_comma_not_sniffed(self) -> None:
        body = "Website,Notes\nhttps://sniff.example/a,aaaa\nhttps://sniff2.example/a,aaaa\n"
        self.assertEqual(registry_pull.hosts_from_csv(body), {"sniff.example", "sniff2.example"})

    def test_control_characters_never_printed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="registry-test-") as tmp:
            path = Path(tmp) / "r.csv"
            path.write_text(
                'Website\n"evil\x1b[31m.example"\n"ok.example"\n"ba\u00e9d.example"\n',
                encoding="utf-8",
            )
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                registry_pull.main(["--csv", str(path)])
            text = out.getvalue()
            self.assertNotIn("\x1b", text)
            self.assertIn("ok.example", text.splitlines())
            self.assertIn("xn--bad-cma.example", text.splitlines())

    def test_swallowed_rows_are_counted_and_total_loss_fails(self) -> None:
        body = 'Name,Website\nbad,"' + "a" * 1_200_000 + '\nmore\n"\ngood1,https://good1.example/\n'
        hosts, skipped = registry_pull.hosts_and_skipped(body)
        self.assertEqual(hosts, set())
        self.assertGreaterEqual(skipped, 1)
        with tempfile.TemporaryDirectory(prefix="registry-test-") as tmp:
            path = Path(tmp) / "r.csv"
            path.write_text(body, encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = registry_pull.main(["--csv", str(path), "--fallback", str(path)])
            self.assertNotEqual(rc, 0)
            self.assertRegex(err.getvalue(), r"# skipped \d+ rows")

    def test_partial_skip_reports_but_succeeds(self) -> None:
        body = "Name,Website\nbad," + "a" * 1_200_000 + "\ngood,https://good.example/\n"
        with tempfile.TemporaryDirectory(prefix="registry-test-") as tmp:
            path = Path(tmp) / "r.csv"
            path.write_text(body, encoding="utf-8")
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = registry_pull.main(["--csv", str(path), "--fallback", str(path)])
            self.assertEqual(rc, 0)
            self.assertIn("good.example", out.getvalue())
            self.assertIn("# skipped 1 rows", err.getvalue())

    def test_underscore_hosts_are_printed(self) -> None:
        self.assertEqual(registry_pull.printable_host("my_broker.example"), "my_broker.example")

    def test_printable_host(self) -> None:
        self.assertEqual(registry_pull.printable_host("a-b.example"), "a-b.example")
        self.assertEqual(registry_pull.printable_host("a\nb.example"), "")

    def test_host_validation_duplicate_headers_and_word_boundaries(self) -> None:
        for bad in ("foo-.com", "a.-b.com", "a.xn---", "privacy.html", "schema.sql"):
            self.assertEqual(registry_pull.host_of(bad), "", bad)
        self.assertEqual(registry_pull.host_of("https://www.co.uk"), "www.co.uk")
        self.assertEqual(registry_pull.host_of("https://www.com"), "www.com")
        dup = "Name,Website,Website\nOne,https://first.example,https://second.example\n"
        self.assertEqual(registry_pull.hosts_from_csv(dup), {"first.example", "second.example"})
        false_cols = "Company,Composite Notes,Ghost Field\nOne,foo.example,bar.example\n"
        self.assertEqual(registry_pull.hosts_from_csv(false_cols), set())
        with tempfile.TemporaryDirectory(prefix="registry-test-") as tmp:
            doc = Path(tmp) / "doc.md"
            doc.write_text("Check münchen.de and example.xn--p1ai and example.рф and schema.sql\n", encoding="utf-8")
            got = registry_pull.hosts_in_text(doc)
            self.assertIn("xn--mnchen-3ya.de", got)
            self.assertIn("example.xn--p1ai", got)
            self.assertNotIn("schema.sql", got)


if __name__ == "__main__":
    unittest.main()
