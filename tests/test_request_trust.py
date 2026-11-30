# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Who may talk to the loopback dashboard, what it will bind, and how it escapes what it prints."""

from __future__ import annotations

import contextlib
import email.message
import gc
import http.client
import io
import os
import shutil
import socketserver
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote, urlencode

import test_ryd as support

ryd = support.ryd
REPO = support.REPO

FORM = "application/x-www-form-urlencoded"
SETTINGS = {"cadence_hours": "24", "anonymity_mode": "dedicated", "timezone": "UTC", "refresh_seconds": "30"}


class FakeHandler(ryd.Handler):
    """A Handler with no socket, so tests can choose the peer address and headers."""

    def __init__(self, headers: dict[str, str], *, client=("127.0.0.1", 50000), path="/settings",
                 body: bytes = b"") -> None:  # no super().__init__: it would serve a socket
        self.headers = email.message.Message()
        for key, value in headers.items():
            self.headers[key] = value
        self.client_address = client
        self.path = path
        self.rfile = io.BytesIO(body)
        self.sent: list[tuple[int, bytes]] = []
        self.redirected: list[str] = []

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.sent.append((code, body))

    def _redirect(self, location: str) -> None:
        self.redirected.append(location)


class DashboardServerCase(support.WorkspaceCase):
    """A real loopback server on a throwaway workspace (not a subclass of HttpTests)."""

    NAME = "Test Person"

    def setUp(self) -> None:
        super().setUp()
        with self.connect() as con:
            self.pid = support.add_primary(con, name=self.NAME)
            con.commit()
        self._saved = (getattr(ryd.Handler, "db_path", None), ryd.Handler.allow_remote_preview)
        ryd.Handler.db_path = self.db
        ryd.Handler.allow_remote_preview = False
        self.server = ryd.ThreadingHTTPServer(("127.0.0.1", 0), ryd.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.port = int(self.server.server_address[1])
        self.host = f"127.0.0.1:{self.port}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        if self._saved[0] is not None:
            ryd.Handler.db_path = self._saved[0]
        ryd.Handler.allow_remote_preview = self._saved[1]
        super().tearDown()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            payload = response.read()
            return response.status, {k.lower(): v for k, v in response.getheaders()}, payload
        finally:
            conn.close()

    def post_settings(self, headers: dict[str, str], body: str | None = None):
        body = urlencode(SETTINGS) if body is None else body
        return self.request("POST", "/settings", body, {"Content-Type": FORM, **headers})


class PostOriginTests(DashboardServerCase):
    def test_same_origin_post_is_the_baseline(self) -> None:
        status, headers, _ = self.post_settings({"Host": self.host, "Origin": f"http://{self.host}"})
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/settings?ok=Saved.")

    def test_foreign_host_header_is_refused_even_with_a_matching_origin(self) -> None:
        status, _, payload = self.post_settings({"Host": "evil.example", "Origin": "http://evil.example"})
        self.assertEqual(status, 403)
        self.assertIn(b"untrusted Host", payload)

    def test_dns_rebinding_host_with_port_is_refused(self) -> None:
        status, _, _ = self.post_settings({"Host": "evil.example:8765", "Origin": "http://evil.example:8765"})
        self.assertEqual(status, 403)

    def test_opaque_origins_are_refused(self) -> None:
        for origin in ("null", "file://", "file:///etc/passwd", f"ftp://{self.host}", "evil.example"):
            with self.subTest(origin=origin):
                status, _, payload = self.post_settings({"Host": self.host, "Origin": origin})
                self.assertEqual(status, 403)
                self.assertIn(b"cross-origin", payload)

    def test_cross_site_origin_is_refused(self) -> None:
        for origin in ("https://evil.example", f"http://evil.example:{self.port}", f"http://127.0.0.1:{self.port + 1}"):
            with self.subTest(origin=origin):
                status, _, _ = self.post_settings({"Host": self.host, "Origin": origin})
                self.assertEqual(status, 403)

    def test_referer_only_cross_site_post_is_refused(self) -> None:
        status, _, payload = self.post_settings({"Host": self.host, "Referer": "https://evil.example/form.html"})
        self.assertEqual(status, 403)
        self.assertIn(b"cross-origin", payload)

    def test_referer_only_same_site_post_is_accepted(self) -> None:
        status, _, _ = self.post_settings({"Host": self.host, "Referer": f"http://{self.host}/settings"})
        self.assertEqual(status, 303)

    def test_origin_wins_over_a_friendly_referer(self) -> None:
        status, _, _ = self.post_settings(
            {"Host": self.host, "Origin": "https://evil.example", "Referer": f"http://{self.host}/settings"}
        )
        self.assertEqual(status, 403)

    def test_no_origin_and_no_referer_is_allowed_for_local_automation(self) -> None:
        status, _, _ = self.post_settings({"Host": self.host})
        self.assertEqual(status, 303)

    def test_refused_post_changes_nothing(self) -> None:
        with self.connect(readonly=True) as con:
            before = [tuple(r) for r in con.execute("SELECT key, value FROM config ORDER BY key")]
        body = urlencode({**SETTINGS, "cadence_hours": "72", "timezone": "Pacific/Auckland"})
        for headers in ({"Host": "evil.example", "Origin": "http://evil.example"},
                        {"Host": self.host, "Origin": "null"}):
            self.post_settings(headers, body)
        with self.connect(readonly=True) as con:
            after = [tuple(r) for r in con.execute("SELECT key, value FROM config ORDER BY key")]
        self.assertEqual(before, after)


class PostBodyTests(DashboardServerCase):
    def trusted(self, **extra: str) -> dict[str, str]:
        return {"Host": self.host, "Origin": f"http://{self.host}", **extra}

    def assert_err_redirect(self, status, headers, dest="/settings") -> None:
        self.assertEqual(status, 303)
        self.assertTrue(headers["location"].startswith(dest + "?err="), headers["location"])

    def test_non_form_content_type_redirects_with_error(self) -> None:
        for ctype in ("text/plain", "application/json", "multipart/form-data; boundary=x"):
            with self.subTest(content_type=ctype):
                body = urlencode(SETTINGS)
                status, headers, _ = self.request(
                    "POST", "/settings", body, {**self.trusted(), "Content-Type": ctype}
                )
                self.assert_err_redirect(status, headers)
                self.assertIn("form-encoded", headers["location"].replace("%20", " ").lower())

    def test_missing_content_type_redirects_with_error(self) -> None:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.putrequest("POST", "/roster", skip_host=True)
            conn.putheader("Host", self.host)
            conn.putheader("Content-Length", "0")
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.status, 303)
            self.assertTrue(response.getheader("Location").startswith("/roster?err="))
        finally:
            conn.close()

    def test_form_content_type_with_charset_is_accepted(self) -> None:
        status, headers, _ = self.request(
            "POST", "/settings", urlencode(SETTINGS),
            {**self.trusted(), "Content-Type": "Application/X-WWW-Form-Urlencoded; charset=UTF-8"},
        )
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/settings?ok=Saved.")

    def test_oversized_body_is_refused(self) -> None:
        body = "x=" + "a" * (64_001 - 2)
        self.assertEqual(len(body), 64_001)
        status, headers, _ = self.request("POST", "/settings", body, {**self.trusted(), "Content-Type": FORM})
        self.assert_err_redirect(status, headers)
        self.assertIn("too%20large", headers["location"])

    def test_negative_content_length_is_refused(self) -> None:
        status, headers, _ = self.request(
            "POST", "/roster", None, {**self.trusted(), "Content-Type": FORM, "Content-Length": "-1"}
        )
        self.assert_err_redirect(status, headers, dest="/roster")

    def test_garbage_content_length_is_refused(self) -> None:
        status, headers, _ = self.request(
            "POST", "/settings", None, {**self.trusted(), "Content-Type": FORM, "Content-Length": "abc"}
        )
        self.assert_err_redirect(status, headers)
        self.assertIn("Content-Length", headers["location"])

    def test_read_post_size_boundary(self) -> None:
        def run(length: int, raw: bytes | None = None) -> dict[str, str]:
            data = raw if raw is not None else b"k=" + b"a" * (length - 2)
            handler = FakeHandler({"Content-Type": FORM, "Content-Length": str(len(data))}, body=data)
            return ryd.read_post(handler)

        self.assertEqual(len(run(64_000)["k"]), 63_998)
        with self.assertRaisesRegex(ValueError, "too large"):
            run(64_001)

    def test_post_to_unknown_path_is_404(self) -> None:
        status, _, _ = self.request("POST", "/elsewhere", urlencode(SETTINGS),
                                    {**self.trusted(), "Content-Type": FORM})
        self.assertEqual(status, 404)


class PeerAndHostTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-trust-")
        self.db = ryd.init_workspace(Path(self.tmp.name) / "ws")
        self._saved = (getattr(ryd.Handler, "db_path", None), ryd.Handler.allow_remote_preview)
        ryd.Handler.db_path = self.db
        ryd.Handler.allow_remote_preview = False

    def tearDown(self) -> None:
        if self._saved[0] is not None:
            ryd.Handler.db_path = self._saved[0]
        ryd.Handler.allow_remote_preview = self._saved[1]
        self.tmp.cleanup()

    def post(self, client, **headers):
        base = {"Host": "127.0.0.1:8765", "Content-Type": FORM}
        body = urlencode(SETTINGS).encode()
        base["Content-Length"] = str(len(body))
        handler = FakeHandler({**base, **headers}, client=client, body=body)
        handler.do_POST()
        return handler

    def test_non_loopback_peer_is_refused(self) -> None:
        for peer in ("203.0.113.9", "10.0.0.5", "::ffff:127.0.0.1", "fe80::1"):
            with self.subTest(peer=peer):
                handler = self.post((peer, 40000))
                self.assertEqual([c for c, _ in handler.sent], [403])
                self.assertIn(b"loopback only", handler.sent[0][1])
                self.assertEqual(handler.redirected, [])

    def test_loopback_peers_are_served(self) -> None:
        for peer in ("127.0.0.1", "::1"):
            with self.subTest(peer=peer):
                handler = self.post((peer, 40000))
                self.assertEqual(handler.sent, [])
                self.assertEqual(handler.redirected, ["/settings?ok=Saved."])

    def test_remote_preview_allows_a_remote_peer(self) -> None:
        ryd.Handler.allow_remote_preview = True
        handler = self.post(("203.0.113.9", 40000), Host="preview.example:8765")
        self.assertEqual(handler.sent, [])
        self.assertEqual(handler.redirected, ["/settings?ok=Saved."])

    def host_ok(self, host: str | None, preview: bool = False) -> bool:
        headers = {} if host is None else {"Host": host}
        handler = FakeHandler(headers)
        handler.allow_remote_preview = preview
        return ryd.trusted_request_host(handler)

    def test_trusted_request_host_accepts_exactly_loopback_names(self) -> None:
        for host in ("127.0.0.1", "127.0.0.1:8765", "localhost", "localhost:8765", "LocalHost:80",
                     "[::1]", "[::1]:8765"):
            with self.subTest(host=host):
                self.assertTrue(self.host_ok(host))

    def test_trusted_request_host_rejects_everything_else(self) -> None:
        for host in ("evil.example", "evil.example:8765", "127.0.0.1.evil.example", "localhost.evil.example",
                     "evil-localhost", "0.0.0.0", "0.0.0.0:8765", "192.168.1.5:8765", "[::2]:8765",
                     "[::]", "", None):
            with self.subTest(host=host):
                self.assertFalse(self.host_ok(host))

    def test_remote_preview_trusts_any_host(self) -> None:
        self.assertTrue(self.host_ok("preview.example", preview=True))

    def test_get_with_foreign_host_is_refused(self) -> None:
        handler = FakeHandler({"Host": "evil.example"}, path="/export.csv")
        handler.do_GET()
        self.assertEqual([c for c, _ in handler.sent], [403])


def _server_patches(side_effect):
    """Patch every server class serve() may pick (the IPv6 one exists only with PR 35), and fail fast
    if anything ever reaches serve_forever instead of blocking the suite."""
    stack = contextlib.ExitStack()
    for name in ("ThreadingHTTPServer", "ThreadingHTTPServerV6"):
        if hasattr(ryd, name):
            stack.enter_context(mock.patch.object(ryd, name, side_effect=side_effect))
    stack.enter_context(mock.patch.object(socketserver.BaseServer, "serve_forever",
                                          side_effect=AssertionError("serve_forever must not run")))
    return stack


class BindTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-bind-")
        self.workspace = Path(self.tmp.name) / "ws"
        self.db = ryd.init_workspace(self.workspace)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def refuse(self, host: str, **kw) -> str:
        err = io.StringIO()
        with _server_patches(AssertionError("must not bind")), \
                mock.patch.dict(os.environ, {"RYD_PREVIEW": kw.pop("preview_env", "")}), \
                contextlib.redirect_stderr(err):
            with self.assertRaises(SystemExit) as raised:
                ryd.serve(self.db, host, 0, **kw)
        self.assertEqual(raised.exception.code, 2)
        return err.getvalue()

    def test_wildcard_ipv6_is_refused_without_binding(self) -> None:
        self.assertIn("Refusing to bind", self.refuse("::"))

    def test_wildcard_ipv4_is_refused_without_binding(self) -> None:
        self.assertIn("Refusing to bind", self.refuse("0.0.0.0", allow_preview=False))

    def test_wildcard_is_refused_even_with_preview_env_when_not_allowed(self) -> None:
        self.assertIn("Refusing to bind", self.refuse("0.0.0.0", allow_preview=False, preview_env="1"))

    def test_lan_address_is_refused_without_binding(self) -> None:
        self.assertIn("Refusing to bind", self.refuse("192.168.1.10"))

    def test_preview_flag_without_env_is_refused(self) -> None:
        self.assertIn("Refusing to bind", self.refuse("0.0.0.0", allow_preview=True))

    def test_loopback_hosts_do_bind(self) -> None:
        for host in ("127.0.0.1", "localhost", "::1"):
            with self.subTest(host=host):
                bound = []

                def fake_server(addr, handler):
                    bound.append(addr)
                    raise KeyboardInterrupt

                with _server_patches(fake_server), contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(KeyboardInterrupt):
                        ryd.serve(self.db, host, 0)
                self.assertEqual(bound, [(host, 0)])
                self.assertFalse(ryd.Handler.allow_remote_preview)

    def test_cmd_serve_defaults_to_loopback(self) -> None:
        with mock.patch.object(ryd, "serve") as serve:
            code = ryd.main(["serve", "--workspace", str(self.workspace)])
        self.assertEqual(code, 0)
        args = serve.call_args.args
        self.assertEqual(args[0], self.db)
        self.assertEqual(args[1], "127.0.0.1")
        self.assertNotIn("allow_preview", serve.call_args.kwargs)


class EscapingTests(DashboardServerCase):
    NAME = "Eve <u>Q</u>"
    BROKER = "<img onerror=x>"
    URL = 'https://example.test/x"onmouseover="y'

    def setUp(self) -> None:
        super().setUp()
        with self.connect() as con:
            con.execute("INSERT INTO broker (name) VALUES (?)", (self.BROKER,))
            bid = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
            con.execute(
                "INSERT INTO listing (person_id, broker_id, url, status, created_at_utc, updated_at_utc)"
                " VALUES (?, ?, ?, 'found', ?, ?)",
                (self.pid, bid, self.URL, ryd.utc_iso(), ryd.utc_iso()),
            )
            ryd.add_identifier(con, self.pid, "alias", "<i>alias</i>")
            con.commit()

    def get(self, path: str) -> str:
        status, _, payload = self.request("GET", path, headers={"Host": self.host})
        self.assertEqual(status, 200, path)
        return payload.decode("utf-8")

    def test_listing_broker_and_url_are_escaped_on_the_report(self) -> None:
        for path in ("/", "/report.html"):
            with self.subTest(path=path):
                html = self.get(path)
                self.assertNotIn("<img onerror=x>", html)
                self.assertIn("&lt;img onerror=x&gt;", html)
                self.assertNotIn('x"onmouseover="y', html)
                self.assertIn("x&quot;onmouseover=&quot;y", html)

    def test_person_name_is_escaped_everywhere_it_is_shown(self) -> None:
        for path in ("/", "/roster"):
            with self.subTest(path=path):
                html = self.get(path)
                self.assertNotIn("<u>Q</u>", html)
                self.assertIn("&lt;u&gt;Q&lt;/u&gt;", html)

    def test_identifier_value_is_escaped_on_the_roster(self) -> None:
        html = self.get("/roster")
        self.assertNotIn("<i>alias</i>", html)
        self.assertIn("&lt;i&gt;alias&lt;/i&gt;", html)

    def test_flash_messages_are_escaped(self) -> None:
        for path in ("/roster", "/settings"):
            with self.subTest(path=path, key="err"):
                html = self.get(f"{path}?err={quote('<b>x</b>')}")
                self.assertNotIn("<b>x</b>", html)
                self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)
            with self.subTest(path=path, key="ok"):
                # Only the one fixed message is ever shown for `ok`; arbitrary text may be dropped.
                self.assertIn("Saved.", self.get(f"{path}?ok=Saved."))
                self.assertNotIn("<b>x</b>", self.get(f"{path}?ok={quote('<b>x</b>')}"))


class EscapeHelperTests(unittest.TestCase):
    def test_cell_escapes_text_and_urls(self) -> None:
        self.assertEqual(ryd.cell("<b>x</b>"), "<td>&lt;b&gt;x&lt;/b&gt;</td>")
        out = ryd.cell('https://example.test/a"b<c>', url=True)
        self.assertIn('href="https://example.test/a&quot;b&lt;c&gt;"', out)
        self.assertNotIn('a"b', out)
        self.assertNotIn("<c>", out)

    def test_cell_does_not_link_unsafe_schemes(self) -> None:
        out = ryd.cell("javascript:alert(1)", url=True)
        self.assertNotIn("<a ", out)
        self.assertEqual(ryd.cell(None), "<td class='empty'>—</td>")

    def test_pill_escapes_status_in_class_and_text(self) -> None:
        out = ryd.pill('"><script>x</script>')
        self.assertNotIn("<script>", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertIn("&quot;&gt;", out)


class PrivateFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ryd-private-")
        self.root = Path(self.tmp.name)
        self.old_umask = os.umask(0)

    def tearDown(self) -> None:
        os.umask(self.old_umask)
        self.tmp.cleanup()

    def mode(self, path: Path) -> int:
        return stat.S_IMODE(path.stat().st_mode)

    def test_existing_world_readable_file_is_tightened(self) -> None:
        target = self.root / "report.html"
        target.write_text("old")
        os.chmod(target, 0o644)
        ryd.write_private_text(target, "new")
        self.assertEqual(self.mode(target), 0o600)
        self.assertEqual(target.read_text(), "new")

    def test_new_file_is_0600_under_a_wide_open_umask(self) -> None:
        target = self.root / "sub" / "report.html"
        ryd.write_private_text(target, "x")
        self.assertEqual(self.mode(target), 0o600)

    def test_new_file_is_created_0600_before_any_chmod(self) -> None:
        target = self.root / "early.html"
        with mock.patch.object(ryd.os, "chmod"):
            ryd.write_private_text(target, "x")
        self.assertEqual(self.mode(target), 0o600)


class WorkspaceGuardTests(unittest.TestCase):
    @staticmethod
    def remove_leak(leaked: Path) -> None:
        """Only does anything if the guard failed and a workspace was created inside the clone."""
        if leaked.is_dir():
            gc.collect()  # init_workspace leaves its sqlite handle to the collector; free it first
            shutil.rmtree(leaked, ignore_errors=True)

    def test_symlink_into_the_clone_is_refused(self) -> None:
        marker = "ryd-symlink-guard-test"
        leaked = REPO / marker
        self.addCleanup(self.remove_leak, leaked)
        with tempfile.TemporaryDirectory(prefix="ryd-link-") as tmp:
            link = Path(tmp) / "link"
            os.symlink(REPO, link)
            with self.assertRaisesRegex(ValueError, "outside this git clone"):
                ryd.init_workspace(link / marker)
        self.assertFalse(leaked.exists())

    def test_the_clone_itself_is_refused(self) -> None:
        # If the guard regressed, this must fail without touching the checkout: chmod and the
        # database connection are poisoned, and anything that appears is removed afterwards.
        existing = {name for name in ("takedown.db", "evidence", "exports") if (REPO / name).exists()}

        def remove_litter() -> None:
            gc.collect()
            for name in ("takedown.db", "evidence", "exports"):
                if name in existing:
                    continue
                target = REPO / name
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
                elif target.exists():
                    target.unlink()

        self.addCleanup(remove_litter)
        with mock.patch.object(ryd.os, "chmod", side_effect=AssertionError("guard let the clone be chmodded")), \
                mock.patch.object(ryd.sqlite3, "connect", side_effect=AssertionError("guard let the clone be opened")):
            with self.assertRaisesRegex(ValueError, "outside this git clone"):
                ryd.init_workspace(REPO)

    def test_a_sibling_outside_the_clone_is_allowed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="ryd-ok-") as tmp:
            db = ryd.init_workspace(Path(tmp) / "ws")
            self.assertTrue(db.exists())


if __name__ == "__main__":
    unittest.main()
