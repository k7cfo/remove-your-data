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
import re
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
MAX_BYTES = 5_000_000
FETCH_DEADLINE_S = 30.0
FIELD_LIMIT = 1_000_000
PRINTABLE_HOST_RE = re.compile(r"^[a-z0-9._-]+$")  # underscore is not valid DNS but is used in practice

HOST_RE = re.compile(
    r"https?://[^\s)|]+|[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",
)
CELL_SPLIT_RE = re.compile(r"[;,\s]+")
VALID_HOST_RE = re.compile(r"^(?=.{1,253}$)(?!-)([a-z0-9-]{1,63}\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$")


def host_of(value: str) -> str:
    """Return a normalised lowercase hostname, or "" if value is not one."""
    text = value.strip().strip("`<>([\"'").rstrip(".,;>)]`\"'")
    if not text:
        return ""
    if "://" in text:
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
        host = host[4:]
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return ""
    return host if VALID_HOST_RE.match(host) else ""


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


class _HttpsOnlyRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        if urlparse(newurl).scheme.lower() not in ALLOWED_SCHEMES:
            raise urllib.error.URLError(f"refusing redirect to {urlparse(newurl).scheme or 'unknown'}:// target")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_csv(url: str, deadline_s: float | None = None) -> str:
    if urlparse(url).scheme.lower() not in ALLOWED_SCHEMES:
        raise ValueError("only https:// registry URLs are fetched (use a local path for a file)")
    limit = FETCH_DEADLINE_S if deadline_s is None else deadline_s
    end = time.monotonic() + limit
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "remove-your-data registry_pull (stdlib)"},
    )
    opener = urllib.request.build_opener(_HttpsOnlyRedirects)
    chunks: list[bytes] = []
    total = 0
    # The socket timeout is per operation; the deadline bounds the whole download.
    with opener.open(req, timeout=min(30.0, limit)) as resp:
        while True:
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


def hosts_from_csv(body: str) -> set[str]:
    return hosts_and_skipped(body)[0]


def hosts_and_skipped(body: str) -> tuple[set[str], int]:
    """Hosts in the CSV plus how many rows the parser had to skip (csv.Error does not
    resync inside a quoted field, so one bad row can swallow the rows after it)."""
    csv.field_size_limit(FIELD_LIMIT)
    skipped = 0
    reader = csv.DictReader(io.StringIO(body), dialect=csv.excel)
    hosts: set[str] = set()
    try:
        if not reader.fieldnames:
            return hosts, skipped
    except csv.Error:
        return hosts, 1
    fields = [f for f in reader.fieldnames if f]
    urlish = [
        f
        for f in fields
        if re.search(r"url|site|web|domain|host", f, re.I)
    ]
    use = urlish
    if not use:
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
        for key in use:
            val = (row.get(key) or "").strip()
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
    p.add_argument("--csv", default=CA_CSV, help="Registry CSV URL or local path")
    p.add_argument(
        "--fallback",
        default=CA_CSV_PREV,
        help="Second CSV if the first is empty or fails",
    )
    args = p.parse_args(argv)

    known = hosts_in_text(BROKERS) | hosts_in_text(STATUS) | hosts_in_text(DEAD)
    src = args.csv
    body = ""
    tried = [src]
    path = Path(src)
    try:
        body = path.read_text(encoding="utf-8") if path.exists() else fetch_csv(src)
    except Exception as exc:
        print(f"# failed {src}: {exc}", file=sys.stderr)
        if args.fallback and args.fallback != src:
            tried.append(args.fallback)
            fb = Path(args.fallback)
            try:
                body = (
                    fb.read_text(encoding="utf-8")
                    if fb.exists()
                    else fetch_csv(args.fallback)
                )
                src = args.fallback
            except Exception as exc2:
                print(f"# failed {args.fallback}: {exc2}", file=sys.stderr)
                return 1

    registry, skipped = hosts_and_skipped(body)
    if not registry and args.fallback and src != args.fallback:
        print(f"# empty {src}; trying {args.fallback}", file=sys.stderr)
        try:
            body = fetch_csv(args.fallback)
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
