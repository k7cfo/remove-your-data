#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Diff the California data-broker registry CSV against references/brokers.md.

Stdlib only. Prints hostnames in the registry that are not already in the
explicit queue. Does **not** add rows, POST forms, or spray opt-outs.

DROP still covers registered CA brokers for CA residents. Public people-search
pages are filed one-by-one. Registry membership is not a filing queue.

Usage:
  python3 scripts/registry_pull.py
  python3 scripts/registry_pull.py --csv https://cppa.ca.gov/data_broker_registry/registry.csv
"""

from __future__ import annotations

import argparse
import csv
import io
import ipaddress
import math
import re
import socket
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parent.parent
BROKERS = REPO / "references" / "brokers.md"
STATUS = REPO / "STATUS.md"
DEAD = REPO / "references" / "dead-urls.md"

CA_CSV = "https://cppa.ca.gov/data_broker_registry/registry.csv"
CA_CSV_PREV = "https://cppa.ca.gov/data_broker_registry/registry2025.csv"

ALLOWED_SCHEMES = ("https",)
ALLOW_PRIVATE_HOSTS = False
MAX_REDIRECTS = 5
MAX_BYTES = 5_000_000
FETCH_DEADLINE_S = 30.0
FIELD_LIMIT = 1_000_000
PRINTABLE_HOST_RE = re.compile(r"^[a-z0-9._-]+$")  # underscore is not valid DNS but is used in practice

HOST_RE = re.compile(
    r"https?://[^\s)|]+|[^\s/()<>\"'`@]+\.(?:xn--[a-zA-Z0-9-]{2,59}|[a-zA-Z]{2,63}|[^\W\d_]{2,24})",
)
CELL_SPLIT_RE = re.compile(r"[;,\s]+")
VALID_HOST_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:[a-z]{2,63}|xn--[a-z0-9](?:[a-z0-9-]{0,57}[a-z0-9])?)$"
)
URL_COL_RE = re.compile(
    r"(?:^|[^a-z])(?:url|urls|website|websites|site|sites|web|domain|domains|host|hosts)(?:[^a-z]|$)",
    re.I,
)
_PUBLIC_2LABEL_SUFFIXES = frozenset({
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au",
    "co.jp", "ne.jp", "or.jp", "com.br", "co.nz", "co.za", "com.mx",
    "co.in", "com.cn", "com.sg", "com.hk", "com.tw",
})
_NON_TLD_EXTS = frozenset({
    "sql", "html", "htm", "txt", "json", "csv", "css", "doc", "docx",
    "pdf", "png", "svg", "jpg", "jpeg", "gif", "webp", "yml", "yaml",
    "xml", "toml", "ini", "cfg", "log", "tar", "gz",
})


def host_of(value: str) -> str:
    """Return a normalised lowercase hostname, or "" if value is not one."""
    text = value.strip().strip("`<>([\"'").rstrip(".,;>)]`\"'")
    if not text:
        return ""
    had_scheme = "://" in text
    if had_scheme:
        try:
            host = (urlparse(text).hostname or "").lower()
        except ValueError:
            return ""
    else:
        host = re.split(r"[/?#]", text, maxsplit=1)[0]
        if "@" in host:
            host = host.rsplit("@", 1)[-1]
        host = re.sub(r":\d*$", "", host).lower()
    host = host.rstrip(".")
    if host.startswith("www."):
        rest = host[4:]
        if "." in rest and rest not in _PUBLIC_2LABEL_SUFFIXES:
            host = rest
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return ""
    if not VALID_HOST_RE.match(host):
        return ""
    if not had_scheme and host.rsplit(".", 1)[-1] in _NON_TLD_EXTS:
        return ""
    return host


def hosts_in_text(path: Path) -> set[str]:
    if not path.exists():
        return set()
    found: set[str] = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        for match in HOST_RE.findall(raw):
            host = host_of(match)
            if host:
                found.add(host)
    return found


def _is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return _is_public_ip(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            return _is_public_ip(ip.sixtofour)
        if ip.teredo is not None:
            return False
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def _check_fetch_target(url: str) -> None:
    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise ValueError(f"invalid URL: {exc}") from exc
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise ValueError("only https:// registry URLs are fetched (use a local path for a file)")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("refusing URL with embedded credentials")
    host = (parsed.hostname or "").strip(".").lower()
    if not host:
        raise ValueError("missing host in registry URL")
    if ALLOW_PRIVATE_HOSTS:
        return
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError(f"refusing private or local host: {host}")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        if not _is_public_ip(ip):
            raise ValueError(f"refusing non-public address: {host}")
        return
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise urllib.error.URLError(f"cannot resolve host {host}: {exc}") from exc
    if not infos:
        raise urllib.error.URLError(f"cannot resolve host {host}")
    for _fam, _type, _proto, _canon, sockaddr in infos:
        addr = sockaddr[0]
        try:
            resolved = ipaddress.ip_address(addr.split("%", 1)[0])
        except ValueError as exc:
            raise ValueError(f"refusing unparseable address for {host}") from exc
        if not _is_public_ip(resolved):
            raise ValueError(f"refusing non-public address for {host}")


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def __init__(self, deadline: float, limit: float) -> None:
        super().__init__()
        self._deadline = deadline
        self._limit = limit

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        if time.monotonic() > self._deadline:
            raise TimeoutError(f"download took longer than {self._limit:g}s")
        try:
            _check_fetch_target(newurl)
        except ValueError as exc:
            raise urllib.error.URLError(f"refusing redirect target: {exc}") from exc
        nxt = super().redirect_request(req, fp, code, msg, headers, newurl)
        if nxt is not None:
            remaining = self._deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"download took longer than {self._limit:g}s")
            nxt.timeout = min(30.0, max(0.05, remaining))
        return nxt


def _set_resp_timeout(resp: object, remaining: float) -> None:
    try:
        sock = resp.fp.raw._sock  # type: ignore[attr-defined]
        if sock is not None:
            sock.settimeout(min(30.0, max(0.05, remaining)))
    except Exception:
        pass


def fetch_csv(url: str, deadline_s: float | None = None) -> str:
    limit = FETCH_DEADLINE_S if deadline_s is None else float(deadline_s)
    if not math.isfinite(limit) or limit <= 0:
        raise ValueError("deadline_s must be a positive number")
    _check_fetch_target(url)
    end = time.monotonic() + limit
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "remove-your-data registry_pull (stdlib)"},
    )
    opener = urllib.request.build_opener(_SafeRedirects(end, limit))
    chunks: list[bytes] = []
    total = 0
    remaining = end - time.monotonic()
    if remaining <= 0:
        raise TimeoutError(f"download took longer than {limit:g}s")
    # The socket timeout is tightened to the remaining overall deadline across redirects and reads.
    with opener.open(req, timeout=min(30.0, max(0.05, remaining))) as resp:
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"download took longer than {limit:g}s")
            _set_resp_timeout(resp, remaining)
            chunk = resp.read1(8192)  # returns what has arrived, so a trickle cannot block a whole 8 KiB read
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BYTES:
                raise ValueError(f"response larger than {MAX_BYTES} bytes")
            if time.monotonic() > end:
                raise TimeoutError(f"download took longer than {limit:g}s")
            chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", "replace")


def read_local_csv(path: Path) -> str:
    if not path.is_file():
        raise ValueError(f"local registry path is not a regular file: {path}")
    with path.open("rb") as handle:
        raw = handle.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"local file larger than {MAX_BYTES} bytes")
    return raw.decode("utf-8", "replace")


def _load_source(src: str) -> str:
    path = Path(src)
    if path.exists():
        return read_local_csv(path)
    return fetch_csv(src)


def hosts_from_csv(body: str) -> set[str]:
    return hosts_and_skipped(body)[0]


def hosts_and_skipped(body: str) -> tuple[set[str], int]:
    """Hosts in the CSV plus how many rows the parser had to skip (csv.Error does not
    resync inside a quoted field, so one bad row can swallow the rows after it)."""
    csv.field_size_limit(FIELD_LIMIT)
    skipped = 0
    reader = csv.reader(io.StringIO(body), dialect=csv.excel)
    hosts: set[str] = set()
    try:
        header = next(reader, None)
    except csv.Error:
        return hosts, 1
    if not header:
        return hosts, skipped
    use_indices = [
        idx
        for idx, col in enumerate(header)
        if col and URL_COL_RE.search(col)
    ]
    if not use_indices:
        # No URL-like column: scanning every column would emit prose as hosts.
        return hosts, skipped
    while True:
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error:
            skipped += 1
            continue  # one oversized or malformed row must not abort the run
        for idx in use_indices:
            if idx >= len(row):
                continue
            val = (row[idx] or "").strip()
            if not val:
                continue
            # A cell can hold several hosts ("a.com; www.b.com") or prose.
            for token in CELL_SPLIT_RE.split(val):
                try:
                    host = host_of(token)
                except ValueError:
                    continue
                if host:
                    hosts.add(host)
    return hosts, skipped


def printable_host(host: str) -> str:
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return ""
    return ascii_host if PRINTABLE_HOST_RE.match(ascii_host) else ""


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--csv",
        default=CA_CSV,
        help="Trusted HTTPS registry CSV URL or local file path (stdlib urllib cannot pin DNS between check and connect)",
    )
    p.add_argument(
        "--fallback",
        default=CA_CSV_PREV,
        help="Second trusted HTTPS registry CSV URL or local path if the first is empty or fails",
    )
    args = p.parse_args(argv)

    known = hosts_in_text(BROKERS) | hosts_in_text(STATUS) | hosts_in_text(DEAD)
    src = args.csv
    body = ""
    tried = [src]
    try:
        body = _load_source(src)
    except Exception as exc:
        print(f"# failed {src}: {exc}", file=sys.stderr)
        if args.fallback and args.fallback != src:
            tried.append(args.fallback)
            try:
                body = _load_source(args.fallback)
                src = args.fallback
            except Exception as exc2:
                print(f"# failed {args.fallback}: {exc2}", file=sys.stderr)
                return 1

    registry, skipped = hosts_and_skipped(body)
    if not registry and args.fallback and src != args.fallback:
        print(f"# empty {src}; trying {args.fallback}", file=sys.stderr)
        if args.fallback not in tried:
            tried.append(args.fallback)
        try:
            body = _load_source(args.fallback)
            src = args.fallback
            registry, skipped = hosts_and_skipped(body)
        except Exception as exc:
            print(f"# failed {args.fallback}: {exc}", file=sys.stderr)
            return 1

    if skipped:
        print(f"# skipped {skipped} rows", file=sys.stderr)
    if not registry:
        print(
            f"# no registry hosts from {', '.join(tried)}; not reporting an empty registry",
            file=sys.stderr,
        )
        if skipped:
            print("# no hosts found and rows were skipped: the registry file looks damaged", file=sys.stderr)
        return 1

    missing = sorted(h for h in registry if h not in known)
    print(f"# source {src}")
    print(f"# registry hosts {len(registry)}")
    print(f"# already in queue/status/dead {len(registry & known)}")
    print(f"# not in explicit queue {len(missing)}")
    print("# Do not POST a generic form to these rows. Confirm a live people-search")
    print("# opt-out URL before adding. DROP covers CA-registered brokers for CA residents.")
    for host in missing:
        safe = printable_host(host)
        if safe:
            print(safe)
    return 0


if __name__ == "__main__":
    sys.exit(main())
