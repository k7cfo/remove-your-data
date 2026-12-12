#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Workspace helper and localhost running-report dashboard. Stdlib only."""

from __future__ import annotations

import argparse
import csv
import errno
import io
import json
import os
import re
import secrets
import socket
import sqlite3
import stat
import sys
try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore[assignment]
from contextlib import closing
import unicodedata
import zoneinfo
import tempfile
from datetime import date, datetime, timedelta, timezone
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlparse, urlsplit, urlunsplit
from urllib.request import Request, urlopen

SCHEMA = Path(__file__).resolve().parent / "schema.sql"
REPO = SCHEMA.parent.parent
DEAD_URLS = REPO / "references" / "dead-urls.md"
STATUSES = (
    "found",
    "filed",
    "pending_verify",
    "pending_drop",
    "gone",
    "leftover",
    "blocked",
)
REGION_CODES = ("NA", "SA", "EU", "AF", "AS", "OC", "UNKNOWN")
REGION_LABELS = (
    "North America", "South America", "Europe", "Africa", "Asia", "Oceania", "Unknown"
)
REGION_ANCHORS = (
    (185, 135), (250, 255), (430, 115), (430, 220),
    (565, 145), (635, 280), (750, 330),
)
RELATIONSHIPS = ("self", "spouse", "partner", "child", "parent", "other")
CONSENT = ("self", "parent_of_minor", "authorized_agent", "unconfirmed")
# Allow-list used by every consent gate: anything else (typos, case, blanks,
# NULL) counts as not consented. Keep in sync with ryd_reply.CONSENT_OK.
CONSENT_OK = ("self", "parent_of_minor", "authorized_agent")


def consent_ok(basis: object) -> bool:
    """True only for an exact, known consented basis; fails closed otherwise."""
    return basis in CONSENT_OK
IDENT_KINDS = (
    "name",
    "alias",
    "address",
    "prior_address",
    "city",
    "phone",
    "email",
    "dob",
    "maid",
    "vin",
    "keep_host",
    "keep_url",
    "other",
)
KEEP_KINDS = frozenset({"keep_host", "keep_url"})
IDENT_LABELS = {
    "name": "Legal name",
    "alias": "Other names & nicknames",
    "address": "Current street address",
    "prior_address": "Past street addresses",
    "city": "Cities lived in",
    "phone": "Phone numbers",
    "email": "Verify emails",
    "dob": "Date of birth",
    "maid": "Mobile ad ID",
    "vin": "Vehicle VIN",
    "keep_host": "Leave this website up (domain)",
    "keep_url": "Leave this page up (exact link)",
    "other": "Other details",
}
CONSENT_LABELS = {
    "self": "This is me",
    "authorized_agent": "They asked me to help",
    "parent_of_minor": "Parent or guardian of a minor",
    "unconfirmed": "Not yet (do not search)",
}
RELATIONSHIP_LABELS = {
    "self": "You",
    "spouse": "Spouse",
    "partner": "Partner",
    "child": "Child",
    "parent": "Parent",
    "other": "Friend or other family",
}
DRAFT_KIND_LABELS = {
    "follow_up": "follow-up letter",
    "final_notice": "final notice",
    "regulator": "regulator complaint",
    "appeal": "appeal letter",
}
DECEASED_GUIDANCE = (
    "This person is marked deceased. Living-person opt-outs, CA DROP, and state privacy requests "
    "do not apply; use each broker's own memorial or executor process instead (many accept an "
    "obituary link or a brief privacy-team email without full probate paperwork)."
)
# Statuses a hand-recorded listing can start in. pending_drop belongs to the California DROP flow.
LISTING_STATUSES = ("found", "filed", "pending_verify", "gone", "leftover", "blocked")
LISTING_URL_MAX = 2048
MAX_PEOPLE = 12
MAX_IDENTS = 40
SETTINGS_DEFAULTS = {
    "cadence_hours": "168",
    "anonymity_mode": "dedicated",
    "timezone": "UTC",
    "refresh_seconds": "30",
    "paused": "0",
}
GEAR_LINK = (
    '<a class="gear" href="/settings" title="Settings" aria-label="Settings">'
    '<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" '
    'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
    'stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="12" cy="12" r="3"/>'
    '<path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06'
    'a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 '
    '1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06'
    'A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 '
    '0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 '
    '1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 '
    '1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 '
    '0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>'
    "</svg></a>"
)
THEME_BOOT = (
    "<script>(function(){try{var t=localStorage.getItem('ryd-theme');"
    "if(t==='light'||t==='dark')document.documentElement.setAttribute('data-theme',t);}"
    "catch(e){}})();</script>"
)
THEME_CTRL = (
    '<button type="button" class="theme-toggle" id="themeBtn" aria-label="Theme">sys</button>'
    "<script>(function(){var k='ryd-theme',o=['system','light','dark'];"
    "function lab(t){return t==='dark'?'dk':t==='light'?'lt':'sys';}"
    "function apply(t){var r=document.documentElement;"
    "if(!t||t==='system')r.removeAttribute('data-theme');else r.setAttribute('data-theme',t);"
    "var b=document.getElementById('themeBtn');if(b)b.textContent=lab(t||'system');}"
    "var cur='system';try{cur=localStorage.getItem(k)||'system';}catch(e){}"
    "apply(cur);"
    "var b=document.getElementById('themeBtn');"
    "if(b)b.addEventListener('click',function(){var n=o[(o.indexOf(cur)+1)%3];cur=n;"
    "try{if(n==='system')localStorage.removeItem(k);else localStorage.setItem(k,n);}catch(e){}"
    "apply(n);});})();</script>"
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    dt = dt or utcnow()
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(value: str | None) -> datetime | None:
    if not isinstance(value, str) or not value:  # a BLOB or number in a date column is no date
        return None
    raw = value.strip().replace("Z", "+00:00").replace("z", "+00:00")
    try:
        dt = _report_module().fromiso(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def is_paused(settings: dict[str, str]) -> bool:
    return _report_module().is_paused(settings)


class ClosingConnection(sqlite3.Connection):
    """``with connect(...) as con`` commits or rolls back, then closes.

    Plain sqlite3 connections only end the transaction on ``with`` exit and stay
    open until garbage collection, which leaks file handles in ``serve``.
    """

    def __exit__(self, *exc: Any) -> bool:
        try:
            return bool(super().__exit__(*exc))
        finally:
            self.close()


def connect(db: Path, readonly: bool) -> sqlite3.Connection:
    # sqlite3.connect creates an empty file for a missing path; refuse instead so
    # a mistyped --workspace never leaves a stray 0-byte takedown.db behind.
    if not db.exists():
        raise FileNotFoundError(
            f"No workspace database at {db}. Run: ryd.py init --workspace {db.parent}"
        )
    if readonly:
        uri = db.resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, factory=ClosingConnection)
    else:
        con = sqlite3.connect(db, factory=ClosingConnection)
    try:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
    except Exception:
        con.close()
        raise
    return con


def begin_write(con: sqlite3.Connection) -> None:
    """Take the write lock before a check-then-insert, so two writers cannot both pass the check."""
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")


def table_cols(con: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in con.execute(f"PRAGMA table_info({table})")}


def ensure_column(con: sqlite3.Connection, table: str, name: str, spec: str) -> None:
    if name not in table_cols(con, table):
        con.execute(f"ALTER TABLE {table} ADD COLUMN {name} {spec}")


def schema_create_table(sql: str, name: str) -> str:
    token = f"CREATE TABLE IF NOT EXISTS {name} ("
    start = sql.find(token)
    if start < 0:
        raise RuntimeError(f"schema missing {name}")
    depth = 0
    for i, ch in enumerate(sql[start:], start):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                stmt = sql[start : i + 1]
                return stmt.replace("CREATE TABLE IF NOT EXISTS", "CREATE TABLE", 1)
    raise RuntimeError(f"unclosed CREATE TABLE {name}")


def schema_table_indexes(sql: str, name: str) -> list[str]:
    pat = re.compile(
        rf"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+\w+\s+ON\s+{re.escape(name)}\b[^;]*;",
        re.IGNORECASE,
    )
    return [m.group(0) for m in pat.finditer(sql)]


def rebuild_table(con: sqlite3.Connection, sql: str, name: str) -> None:
    """Recreate ``name`` from schema.sql, keeping rows, indexes, and child foreign keys.

    ``ALTER TABLE x RENAME`` rewrites foreign keys in child tables to follow
    the renamed table, so renaming the old table out of the way leaves the
    children pointing at a table that is then dropped. Build the new table
    under a temporary name and rename it into place instead.
    """
    cols = ", ".join(sorted(table_cols(con, name)))
    tmp = f"{name}_new"
    con.commit()
    con.execute("PRAGMA foreign_keys = OFF")
    con.execute("PRAGMA legacy_alter_table = ON")
    try:
        con.execute(f"DROP TABLE IF EXISTS {tmp}")
        stmt = schema_create_table(sql, name)
        con.execute(stmt.replace(f"CREATE TABLE {name}", f"CREATE TABLE {tmp}", 1))
        con.execute(f"INSERT INTO {tmp} ({cols}) SELECT {cols} FROM {name}")
        con.execute(f"DROP TABLE {name}")
        con.execute(f"ALTER TABLE {tmp} RENAME TO {name}")
        for idx_stmt in schema_table_indexes(sql, name):
            con.execute(idx_stmt)
        con.commit()
    except Exception:
        if con.in_transaction:
            con.rollback()
        try:
            con.execute(f"DROP TABLE IF EXISTS {tmp}")
            con.commit()
        except sqlite3.Error:
            pass
        raise
    finally:
        if con.in_transaction:
            con.rollback()
        con.execute("PRAGMA legacy_alter_table = OFF")
        con.execute("PRAGMA foreign_keys = ON")


def rebuild_clock_kinds(con: sqlite3.Connection, sql: str) -> None:
    row = con.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='clock'"
    ).fetchone()
    current = (row[0] if row else "") or ""
    if "relist_90d" in current:
        return
    rebuild_table(con, sql, "clock")


def repair_clock_children(con: sqlite3.Connection, sql: str) -> None:
    """Fix tables an earlier migration left pointing at the dropped clock_rebuild."""
    broken = [
        r[0]
        for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql LIKE '%clock_rebuild%'"
        )
    ]
    for name in broken:
        rebuild_table(con, sql, name)


def load_dead_urls() -> list[tuple[str, str]]:
    if not DEAD_URLS.exists():
        return []
    rows: list[tuple[str, str]] = []
    for line in DEAD_URLS.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            continue
        cols = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cols) < 2:
            continue
        key = cols[0].replace("`", "").replace("*", "").strip()
        if not key or key.lower().startswith("url") or set(key) <= set("-: "):
            continue
        rows.append((key, cols[1]))
    return rows


VIEW_STMT = re.compile(
    r"CREATE\s+VIEW\s+IF\s+NOT\s+EXISTS\s+(\w+)\s+AS\b.*?;", re.IGNORECASE | re.DOTALL
)


def schema_views(sql: str) -> dict[str, str]:
    """Each CREATE VIEW statement in the schema text, keyed by view name."""
    return {m.group(1): m.group(0) for m in VIEW_STMT.finditer(sql)}


def _view_text(stmt: str | None) -> str:
    """Whitespace-normalised view SQL, comparable with sqlite_master.sql."""
    if not stmt:
        return ""
    stmt = re.sub(r"\bIF\s+NOT\s+EXISTS\s+", "", stmt, flags=re.IGNORECASE)
    return " ".join(stmt.rstrip().rstrip(";").split())


def refresh_views(con: sqlite3.Connection, sql: str) -> None:
    """Re-create the schema views only when they differ, inside one transaction.

    executescript() commits first, so dropping a view and re-creating it with
    it left readers in WAL mode with a missing view in between.
    """
    views = schema_views(sql)
    stored = {
        row[0]: row[1]
        for row in con.execute("SELECT name, sql FROM sqlite_master WHERE type = 'view'")
    }
    if all(_view_text(stored.get(n)) == _view_text(v) for n, v in views.items()):
        return
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
    for name in views:
        con.execute(f"DROP VIEW IF EXISTS {name}")
    for stmt in views.values():
        con.execute(stmt)


def migrate(con: sqlite3.Connection) -> None:
    sql = SCHEMA.read_text(encoding="utf-8")
    con.executescript(sql)
    tables = {
        row[0]
        for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    if "person" in tables:
        ensure_column(con, "person", "relationship", "TEXT NOT NULL DEFAULT 'self'")
        ensure_column(
            con, "person", "consent_basis", "TEXT NOT NULL DEFAULT 'self'"
        )
        ensure_column(con, "person", "active", "INTEGER NOT NULL DEFAULT 1")
        ensure_column(con, "person", "drop_filed", "INTEGER NOT NULL DEFAULT 0")
        ensure_column(con, "person", "deceased", "INTEGER NOT NULL DEFAULT 0")
        # Stray values must not read as consented: normalise once (idempotent).
        # Case and padding variants of a known value keep their meaning first.
        con.execute(
            "UPDATE person SET consent_basis = lower(trim(consent_basis)) "
            "WHERE consent_basis IS NOT NULL AND consent_basis != lower(trim(consent_basis))"
        )
        con.execute(
            "UPDATE person SET relationship = lower(trim(relationship)) "
            "WHERE relationship IS NOT NULL AND relationship != lower(trim(relationship))"
        )
        con.execute(
            "UPDATE person SET consent_basis = 'unconfirmed' "
            f"WHERE consent_basis IS NULL OR consent_basis NOT IN ({','.join('?' * len(CONSENT))})",
            CONSENT,
        )
        con.execute(
            "UPDATE person SET relationship = 'other' "
            f"WHERE relationship IS NULL OR relationship NOT IN ({','.join('?' * len(RELATIONSHIPS))})",
            RELATIONSHIPS,
        )
    if "identifier" in tables:
        ensure_column(con, "identifier", "scan", "INTEGER NOT NULL DEFAULT 1")
    if "clock" in tables:
        rebuild_clock_kinds(con, sql)
        repair_clock_children(con, sql)
    ensure_column(
        con, "broker", "operator_region",
        "TEXT NOT NULL DEFAULT 'UNKNOWN' "
        "CHECK (operator_region IN ('NA','SA','EU','AF','AS','OC','UNKNOWN'))",
    )
    # Marks a case whose appeal the person sent, kept through later replies.
    ensure_column(con, "broker_case", "appeal_sent_on", "TEXT")
    if "broker_reply" in tables:
        ensure_column(con, "broker_reply", "link_verdict", "TEXT")
    if "privacy_request" in tables:
        ensure_column(con, "privacy_request", "filing_mode", "TEXT")
        ensure_column(con, "privacy_request", "filing_authority_id", "INTEGER REFERENCES filing_authority(id)")
        ensure_column(con, "privacy_request", "inbox", "TEXT")
    # Old snapshots do not tell us when previous transitions happened.
    con.execute(
        """
        INSERT INTO listing_status_event (listing_id, status, occurred_at_utc)
        SELECT l.id, l.status, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
        FROM listing l
        WHERE NOT EXISTS (
          SELECT 1 FROM listing_status_event e WHERE e.listing_id = l.id
        )
        ORDER BY l.id
        """
    )
    refresh_views(con, sql)
    row = con.execute(
        "SELECT value FROM config WHERE key = 'drop_filed'"
    ).fetchone()
    if row is not None:
        if row[0] not in ("0", "", None):
            con.execute(
                "UPDATE person SET drop_filed = 1 "
                "WHERE COALESCE(relationship, 'self') = 'self' AND drop_filed = 0"
            )
        # One-time backfill from legacy config; clearing prevents reverting update-person --drop-filed 0.
        con.execute("DELETE FROM config WHERE key = 'drop_filed'")
    con.commit()


def get_settings(con: sqlite3.Connection) -> dict[str, str]:
    rows = {
        r["key"]: r["value"]
        for r in con.execute("SELECT key, value FROM config")
    }
    out = dict(SETTINGS_DEFAULTS)
    for key in SETTINGS_DEFAULTS:
        if key in rows and rows[key] not in (None, ""):
            out[key] = str(rows[key])
    if out["refresh_seconds"] not in ("0", "15", "30", "60", "120"):
        out["refresh_seconds"] = SETTINGS_DEFAULTS["refresh_seconds"]
    try:
        hours = int(out["cadence_hours"])
        if not 1 <= hours <= 24 * 365:
            out["cadence_hours"] = SETTINGS_DEFAULTS["cadence_hours"]
        else:
            out["cadence_hours"] = str(hours)
    except ValueError:
        out["cadence_hours"] = SETTINGS_DEFAULTS["cadence_hours"]
    if out["anonymity_mode"] not in ("dedicated", "personal", "max"):
        out["anonymity_mode"] = SETTINGS_DEFAULTS["anonymity_mode"]
    return out


def parse_cadence(raw: str) -> int:
    text = (raw or "").strip().lower()
    aliases = {
        "daily": 24,
        "1d": 24,
        "weekly": 168,
        "7d": 168,
        "monthly": 720,
        "30d": 720,
        "90d": 2160,
        "quarterly": 2160,
    }
    if text in aliases:
        return aliases[text]
    hours: int | None = None
    if text.endswith("d") and text[:-1].isascii() and text[:-1].isdigit():
        hours = int(text[:-1]) * 24
    elif text.endswith("h") and text[:-1].isascii() and text[:-1].isdigit():
        hours = int(text[:-1])
    elif text.isascii() and text.isdigit():
        hours = int(text)
    if hours is not None and 1 <= hours <= 24 * 365:
        return hours
    raise ValueError("Cadence must be like 7d, 24h, or an hour count.")


TIMEZONE_ALIASES = {
    "eastern": "America/New_York",
    "eastern time": "America/New_York",
    "est": "America/New_York",
    "edt": "America/New_York",
    "et": "America/New_York",
    "us/eastern": "America/New_York",
    "central": "America/Chicago",
    "central time": "America/Chicago",
    "cst": "America/Chicago",
    "cdt": "America/Chicago",
    "ct": "America/Chicago",
    "us/central": "America/Chicago",
    "mountain": "America/Denver",
    "mountain time": "America/Denver",
    "mst": "America/Denver",
    "mdt": "America/Denver",
    "mt": "America/Denver",
    "us/mountain": "America/Denver",
    "arizona": "America/Phoenix",
    "pacific": "America/Los_Angeles",
    "pacific time": "America/Los_Angeles",
    "pst": "America/Los_Angeles",
    "pdt": "America/Los_Angeles",
    "pt": "America/Los_Angeles",
    "us/pacific": "America/Los_Angeles",
    "alaska": "America/Anchorage",
    "akst": "America/Anchorage",
    "akdt": "America/Anchorage",
    "hawaii": "Pacific/Honolulu",
    "hst": "Pacific/Honolulu",
    "uk": "Europe/London",
    "gmt": "UTC",
    "bst": "Europe/London",
    "utc": "UTC",
}


def normalize_timezone(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return "UTC"
    return TIMEZONE_ALIASES.get(text.lower(), text)


def valid_timezone(name: str) -> bool:
    """True for an IANA zone name. Rejects control chars/whitespace even if this host ships no tz database."""
    if not name or len(name) > 64 or any(ch.isspace() for ch in name):
        return False
    try:
        check_text(name, "Timezone", 64)
    except ValueError:
        return False
    try:
        zoneinfo.ZoneInfo(name)
        return True
    except zoneinfo.ZoneInfoNotFoundError:
        return not zoneinfo.available_timezones()
    except (ValueError, OSError):
        return False


def apply_settings(con: sqlite3.Connection, fields: dict[str, str]) -> None:
    begin_write(con)
    if "cadence_hours" in fields:
        raw_cadence = fields["cadence_hours"]
    elif "cadence" in fields:
        raw_cadence = fields["cadence"]
    else:
        raw_cadence = "168"
    cadence = parse_cadence(raw_cadence)
    anonymity = fields.get("anonymity_mode") or "dedicated"
    if anonymity not in ("dedicated", "personal", "max"):
        raise ValueError("Anonymity must be dedicated, personal, or max.")
    raw_tz = (fields.get("timezone") or "UTC").strip() or "UTC"
    if len(raw_tz) > 64:
        raise ValueError("Timezone too long.")
    # Validate only a new value: a stored legacy name (US/Eastern is valid on many hosts but not
    # in Debian 13's tz database) must not block pausing or any other unrelated save.
    stored_tz = get_settings(con)["timezone"]
    if raw_tz == stored_tz:
        timezone_name = raw_tz
    else:
        timezone_name = normalize_timezone(raw_tz)
        if not valid_timezone(timezone_name):
            raise ValueError(f"Unknown timezone {raw_tz!r}. Use an IANA name such as America/New_York (or Eastern/Central/Mountain/Pacific).")
    raw_refresh = fields.get("refresh_seconds")
    try:
        refresh = int("30" if raw_refresh is None or str(raw_refresh).strip() == "" else str(raw_refresh).strip())
    except ValueError:
        raise ValueError("Refresh must be 0, 15, 30, 60, or 120 seconds.") from None
    if refresh not in (0, 15, 30, 60, 120):
        raise ValueError("Refresh must be 0, 15, 30, 60, or 120 seconds.")
    paused = "1" if (fields.get("paused") or "").strip().lower() in ("1", "true", "on", "yes") else "0"
    values = {
        "cadence_hours": str(cadence),
        "anonymity_mode": anonymity,
        "timezone": timezone_name,
        "refresh_seconds": str(refresh),
        "paused": paused,
    }
    for key, value in values.items():
        con.execute(
            "INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)",
            (key, value),
        )
    if fields.get("apply_people") in ("1", "true", "on", "yes"):
        con.execute(
            """
            UPDATE person SET cadence_hours = ?, anonymity_mode = ?, timezone = ?
            """,
            (cadence, anonymity, timezone_name),
        )


def init_workspace(workspace: Path) -> Path:
    if workspace.is_symlink():
        raise ValueError("Workspace must not be a symlink.")
    resolved = workspace.resolve()
    if resolved == REPO or REPO in resolved.parents:
        raise ValueError("Workspace must be outside this git clone.")
    created = not workspace.exists()
    mkdir_private(workspace)
    # Only tighten a directory this call made, an empty one, or one holding only
    # entries this skill puts there (the SerpApi budget and the paper-log files
    # SKILL.md says to run init on); never chmod a folder that holds other files.
    ours = {"evidence", "exports", SERPAPI_USAGE_FILE, f".{SERPAPI_USAGE_FILE}.lock",
            "roster.md", "action-log.csv", "leftovers.md", "clocks.md", "serp-hosts.txt"}
    owned = all(
        p.name in ours or p.name.startswith("takedown.db") for p in workspace.iterdir()
    )
    if created or owned:
        os.chmod(workspace, stat.S_IRWXU)
    elif stat.S_IMODE(workspace.stat().st_mode) & 0o077:
        print(f"workspace {workspace} has other files, so its permissions were not changed; "
              "consider chmod 700", file=sys.stderr)
    for name in ("evidence", "exports"):
        sub = workspace / name
        if sub.is_symlink():
            raise ValueError(f"Workspace subdirectory must not be a symlink: {sub}")
        sub_resolved = sub.resolve()
        if sub_resolved == REPO or REPO in sub_resolved.parents or resolved not in sub_resolved.parents:
            raise ValueError(f"Workspace subdirectory escapes workspace: {sub}")
        fresh = not sub.exists()
        sub.mkdir(exist_ok=True)
        if fresh or ((created or owned) and not any(sub.iterdir())):
            os.chmod(sub, stat.S_IRWXU)
    db = workspace / "takedown.db"
    for suffix in ("", "-wal", "-shm", "-journal"):
        entry = workspace / f"takedown.db{suffix}"
        if entry.is_symlink():
            raise ValueError(f"Workspace ledger path must not be a symlink: {entry}")
        entry_resolved = entry.resolve()
        if entry_resolved == REPO or REPO in entry_resolved.parents:
            raise ValueError(f"Workspace ledger must be outside this git clone: {entry}")
    if not db.exists():
        # Private before the first write so SQLite's -wal/-shm sidecars inherit a safe mode.
        flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        os.close(os.open(db, flags, 0o600))
    else:
        os.chmod(db, stat.S_IRUSR | stat.S_IWUSR)
    with closing(sqlite3.connect(db)) as con:
        con.row_factory = sqlite3.Row
        migrate(con)
    os.chmod(db, stat.S_IRUSR | stat.S_IWUSR)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = workspace / f"takedown.db{suffix}"
        if sidecar.exists() and not sidecar.is_symlink():
            os.chmod(sidecar, stat.S_IRUSR | stat.S_IWUSR)
    return db


def seed_demo(con: sqlite3.Connection) -> None:
    now = utcnow()
    started = utc_iso(now - timedelta(days=2))
    due_over = utc_iso(now - timedelta(hours=6))
    due_soon = utc_iso(now + timedelta(days=5))
    drop_due = utc_iso(now + timedelta(days=43))
    con.execute(
        """
        INSERT INTO person (
          legal_name, residency_country, residency_region, timezone,
          cadence_hours, anonymity_mode, household_scope, relationship,
          consent_basis, active, drop_filed, intake_complete,
          created_at_utc, notes
        ) VALUES (?, 'US', 'CA', 'America/Los_Angeles', 168, 'dedicated', 1,
                  'self', 'self', 1, 1, 1, ?, ?)
        """,
        ("Jane Q. Public", started, "Synthetic demo row. Not a real person."),
    )
    pid = int(con.execute("SELECT id FROM person").fetchone()[0])
    con.executemany(
        """
        INSERT INTO identifier (person_id, kind, value, normalized, scan)
        VALUES (?, ?, ?, ?, 1)
        """,
        [
            (pid, "name", "Jane Q. Public", "jane q public"),
            (pid, "alias", "Janie Public", "janie public"),
            (pid, "city", "Sacramento", "sacramento"),
            (pid, "address", "100 Demo Street, Sacramento, CA 95814", "100 demo street sacramento ca 95814"),
            (pid, "phone", "916-555-0142", "9165550142"),
            (pid, "email", "jane.demo@example.com", "jane.demo@example.com"),
        ],
    )
    con.execute(
        """
        INSERT INTO identifier (person_id, kind, value, normalized, scan)
        VALUES (?, 'keep_host', 'linkedin.com', 'linkedin.com', 0)
        """,
        (pid,),
    )
    con.execute(
        """
        INSERT INTO person (
          legal_name, residency_country, residency_region, timezone,
          cadence_hours, anonymity_mode, household_scope, relationship,
          consent_basis, active, drop_filed, intake_complete,
          created_at_utc, notes
        ) VALUES (?, 'US', 'CA', 'America/Los_Angeles', 168, 'dedicated', 1,
                  'child', 'parent_of_minor', 1, 0, 1, ?, ?)
        """,
        ("Alex Public", started, "Demo child. Parent-of-minor consent."),
    )
    kid = int(con.execute("SELECT id FROM person ORDER BY id DESC LIMIT 1").fetchone()[0])
    con.executemany(
        """
        INSERT INTO identifier (person_id, kind, value, normalized, scan)
        VALUES (?, ?, ?, ?, 1)
        """,
        [
            (kid, "name", "Alex Public", "alex public"),
            (kid, "city", "Sacramento", "sacramento"),
            (kid, "address", "100 Demo Street, Sacramento, CA 95814", "100 demo street sacramento ca 95814"),
            (kid, "email", "alex.demo@example.com", "alex.demo@example.com"),
        ],
    )
    con.executemany(
        "INSERT INTO broker (name, family, optout_url, channel) VALUES (?, ?, ?, ?)",
        [
            ("Spokeo", None, "https://www.spokeo.com/optout", "form"),
            ("Whitepages", None, "https://www.whitepages.com/suppression-requests", "form"),
            ("TruePeopleSearch", None, "https://www.truepeoplesearch.com/removal", "form"),
            ("PeopleConnect", "peopleconnect", "https://suppression.peopleconnect.us/", "form"),
        ],
    )
    brokers = {
        row["name"]: row["id"]
        for row in con.execute("SELECT id, name FROM broker")
    }

    def listing(broker: str, url: str, status: str, pii: str, req: str | None = None) -> int:
        con.execute(
            """
            INSERT INTO listing (
              person_id, broker_id, url, found_via, pii_shown, status,
              email_used, request_id, created_at_utc, updated_at_utc
            ) VALUES (?, ?, ?, 'demo search', ?, ?, 'demo@example.com', ?, ?, ?)
            """,
            (pid, brokers[broker], url, pii, status, req, started, utc_iso()),
        )
        return int(con.execute("SELECT last_insert_rowid()").fetchone()[0])

    spokeo = listing(
        "Spokeo",
        "https://www.spokeo.com/p/demo-not-real",
        "pending_verify",
        "name, city",
        "optout_demo_1",
    )
    wp = listing(
        "Whitepages",
        "https://www.whitepages.com/name/demo-not-real",
        "gone",
        "name, street teaser",
        "wp_demo",
    )
    tps = listing(
        "TruePeopleSearch",
        "https://www.truepeoplesearch.com/find/demo-not-real",
        "blocked",
        "name, phone last-4",
    )
    pc = listing(
        "PeopleConnect",
        "https://www.intelius.com/people-search/demo-not-real",
        "leftover",
        "name, relatives teaser",
    )
    con.execute(
        """
        INSERT INTO leftover (listing_id, why, next_step, open, updated_at_utc)
        VALUES (?, ?, ?, 1, ?)
        """,
        (
            tps,
            "403 / Turnstile from datacenter IP",
            "Retry from residential browser or letter",
            utc_iso(),
        ),
    )
    con.execute(
        """
        INSERT INTO leftover (listing_id, why, next_step, open, updated_at_utc)
        VALUES (?, ?, ?, 1, ?)
        """,
        (
            pc,
            "Suppression confirmed; public URL still teases household",
            "Recheck at site_window; escalate if still live",
            utc_iso(),
        ),
    )
    con.executemany(
        """
        INSERT INTO clock (
          person_id, listing_id, broker_id, kind, legal_basis,
          started_at_utc, due_at_utc, status, notes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                pid,
                spokeo,
                brokers["Spokeo"],
                "verify_email",
                "site TOS",
                started,
                due_over,
                "overdue",
                "Confirm link not clicked",
            ),
            (
                pid,
                wp,
                brokers["Whitepages"],
                "site_window",
                "site window 48h",
                started,
                due_soon,
                "done",
                "Public URL 404",
            ),
            (
                pid,
                None,
                None,
                "drop_45d",
                "CA DROP 45-day cycle",
                started,
                drop_due,
                "open",
                "DROP filed (demo)",
            ),
            (
                pid,
                None,
                None,
                "rescan",
                "user cadence",
                started,
                utc_iso(now + timedelta(days=5)),
                "open",
                None,
            ),
            (
                pid,
                wp,
                brokers["Whitepages"],
                "relist_90d",
                "broker re-scrape ~90d",
                started,
                utc_iso(now + timedelta(days=88)),
                "open",
                "Public URL gone; re-search on clock",
            ),
        ],
    )
    con.executemany(
        """
        INSERT INTO action_log (
          person_id, listing_id, broker_id, actor, action, channel,
          request_id, result, evidence_path, listing_url,
          occurred_at_utc, occurred_at_local
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                pid,
                None,
                None,
                "agent",
                "intake",
                "cli",
                None,
                "complete",
                None,
                None,
                started,
                started,
            ),
            (
                pid,
                None,
                None,
                "user",
                "drop_submit",
                "browser",
                "DROP-DEMO",
                "submitted",
                None,
                "https://consumer.drop.privacy.ca.gov/",
                utc_iso(now - timedelta(days=1, hours=4)),
                utc_iso(now - timedelta(days=1, hours=4)),
            ),
            (
                pid,
                spokeo,
                brokers["Spokeo"],
                "agent",
                "file_optout",
                "form",
                "optout_demo_1",
                "pending_verify",
                None,
                "https://www.spokeo.com/p/demo-not-real",
                utc_iso(now - timedelta(hours=20)),
                utc_iso(now - timedelta(hours=20)),
            ),
            (
                pid,
                wp,
                brokers["Whitepages"],
                "user",
                "phone_verify",
                "phone",
                "wp_demo",
                "gone",
                None,
                "https://www.whitepages.com/name/demo-not-real",
                utc_iso(now - timedelta(hours=8)),
                utc_iso(now - timedelta(hours=8)),
            ),
        ],
    )
    con.execute(
        """
        INSERT INTO email_event (
          person_id, listing_id, mailbox, from_domain, subject,
          received_at_utc, had_code_or_link, handled
        ) VALUES (?, ?, ?, ?, ?, ?, 1, 0)
        """,
        (
            pid,
            spokeo,
            "demo@example.com",
            "spokeo.com",
            "Confirm your Spokeo opt-out (demo)",
            utc_iso(now - timedelta(hours=19)),
        ),
    )
    con.execute(
        "INSERT OR REPLACE INTO config (key, value) VALUES ('sample', '1')"
    )
    con.commit()


EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
# No leading [\s,;]* here: that made the match quadratic on a long run of separators
# (",;" * 16000 + "x1a" took 7 s), and digit extraction drops separators anyway.
PHONE_EXT_RE = re.compile(r"(?i)(?:ext\.?|extension|x)\s*\d+\s*$")


def normalize_ident(kind: str, value: str) -> str:
    # NFKC folds width/compatibility forms (fullwidth digits and "@", NFD
    # accents) so the same identifier typed two ways is stored once.
    text = " ".join(unicodedata.normalize("NFKC", value).strip().split())
    if kind == "phone":
        digits = "".join(c for c in PHONE_EXT_RE.sub("", text.split("#", 1)[0]) if c in "0123456789")
        # +1 404 555 0100 and 404-555-0100 are the same US number.
        if len(digits) == 11 and digits.startswith("1"):
            digits = digits[1:]
        return digits
    if kind == "email":
        return text.casefold()
    if kind in KEEP_KINDS:
        raw = text.casefold()
        has_scheme = bool(re.match(r"^[a-z][a-z0-9+.-]*://", raw))
        if kind == "keep_url":
            try:
                parsed = urlparse(raw if has_scheme else f"https://{raw}")
            except ValueError:
                return raw.rstrip("/")  # unparseable (e.g. "["): keep the typed text as before
            return (parsed.geturl() if (has_scheme or parsed.hostname) else raw).rstrip("/")
        # keep_host: reduce any URL, host:port or user@host form to a bare host.
        try:
            host = (urlparse(raw if has_scheme else f"//{raw}").hostname or "").rstrip(".")
        except ValueError:
            host = raw.rstrip(".")  # unparseable (e.g. "["): keep the typed text as before
        if host.startswith("www."):
            host = host[4:]
        return host
    return text.casefold()


def email_dedupe_key(value: str) -> str:
    """Key for 'same mailbox' checks across roster people; stored values stay unchanged."""
    text = normalize_ident("email", value)
    local, sep, domain = text.rpartition("@")
    if not sep:
        return text
    local = local.split("+", 1)[0]
    if domain in ("gmail.com", "googlemail.com"):
        local = local.replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


def list_people(con: sqlite3.Connection) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in con.execute(
            "SELECT * FROM person ORDER BY relationship = 'self' DESC, id ASC"
        )
    ]


def list_idents(con: sqlite3.Connection, person_id: int) -> list[dict[str, Any]]:
    return [
        dict(row)
        for row in con.execute(
            "SELECT * FROM identifier WHERE person_id = ? "
            "ORDER BY kind, id",
            (person_id,),
        )
    ]


def search_eligible(person: dict[str, Any]) -> bool:
    """Only active, living, consented, intake-complete people may be searched for."""
    if person.get("deceased"):
        return False
    consent = person.get("consent_basis")
    # Use the fail-closed consent rule (junk or NULL is refused) when it exists (consent-gate PR).
    ok = consent_ok(consent) if "consent_ok" in globals() else consent != "unconfirmed"
    return bool(person.get("active", 1) and ok and person.get("intake_complete", 0))


def scan_pack(idents: list[dict[str, Any]]) -> list[str]:
    names, cities, streets, phones = [], [], [], []
    for row in idents:
        kind = row["kind"]
        if kind in KEEP_KINDS:
            continue
        if not row.get("scan", 1):
            continue
        # A double quote inside a value would close the quoted search phrase early.
        value = " ".join(_as_text(row.get("value")).replace('"', " ").split())
        if not value:
            continue
        if kind in ("name", "alias"):
            names.append(value)
        elif kind == "city":
            cities.append(value)
        elif kind in ("address", "prior_address"):
            streets.append(value)
        elif kind == "phone":
            digits = normalize_ident("phone", value)
            if len(digits) >= 7:
                phones.append(digits)
                if len(digits) == 10:
                    phones.append(f"{digits[:3]}-{digits[3:6]}-{digits[6:]}")
    queries: list[str] = []
    seen: set[str] = set()

    def add(q: str) -> None:
        if q and q not in seen:
            seen.add(q)
            queries.append(q)

    for name in names:
        add(f'"{name}"')
        for city in cities:
            add(f'"{name}" "{city}"')
        for street in streets:
            add(f'"{name}" "{street}"')
        for site in (
            "spokeo.com",
            "whitepages.com",
            "radaris.com",
            "truepeoplesearch.com",
            "fastpeoplesearch.com",
            "beenverified.com",
            "peoplefinders.com",
            "nuwber.com",
            "thatsthem.com",
            "usphonebook.com",
            "mylife.com",
            "intelius.com",
            "clustrmaps.com",
            "peoplesmart.com",
            "smartbackgroundchecks.com",
            "searchpeoplefree.com",
            "peoplesearchnow.com",
            "infotracer.com",
            "socialcatfish.com",
            "contactout.com",
            "checkpeople.com",
            "fastbackgroundcheck.com",
            "cyberbackgroundchecks.com",
            "familytreenow.com",
            "truthfinder.com",
            "instantcheckmate.com",
            "ussearch.com",
        ):
            add(f'"{name}" site:{site}')
    for phone in phones:
        add(phone)
    return queries


# --- Optional SerpApi multi-engine check (opt-in, default off, watch-only) ---
SERPAPI_ENDPOINT = "https://serpapi.com/search.json"
SERPAPI_DEFAULT_ENGINES = ("google", "bing")
# Engines whose query parameter is not `q`.
SERPAPI_QUERY_PARAM = {"yahoo": "p", "yandex": "text", "naver": "query", "baidu": "q"}


def serpapi_enabled(flag: bool = False) -> bool:
    if not os.environ.get("SERPAPI_API_KEY", "").strip():
        return False
    return flag or os.environ.get("RYD_SERP_PROVIDER", "").strip().lower() == "serpapi"


def serpapi_engines(raw: str | None = None) -> list[str]:
    raw = raw or os.environ.get("SERPAPI_ENGINES", "")
    engines = [e.strip().lower() for e in raw.split(",") if e.strip()]
    return engines or list(SERPAPI_DEFAULT_ENGINES)


def serp_queries(idents: list[dict[str, Any]]) -> list[str]:
    """Name / name+city / name+street / phone queries; no site: fan-out (saves credits)."""
    out: list[str] = []
    seen: set[str] = set()
    for q in scan_pack(idents):
        key = " ".join(q.lower().split())
        if " site:" in q or key in seen:
            continue
        seen.add(key)
        out.append(q)
    return out


SERPAPI_DEFAULT_MONTHLY_CAP = 100  # well under the free plan's 250/mo
SERPAPI_USAGE_FILE = "serpapi-usage.json"


def _load_used(path: Path, month: str) -> int | None:
    """Searches already used this month, 0 for an earlier month, None when unreadable."""
    try:
        data = json.loads(path.read_text())
    except (ValueError, OSError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    stored = data.get("month")
    if not isinstance(stored, str):
        return None
    try:
        stored_month = datetime.strptime(stored, "%Y-%m")
        this_month = datetime.strptime(month, "%Y-%m")
    except ValueError:
        return None  # no readable month: do not treat it as "another month" and reset to 0
    if stored_month > this_month:
        return None  # a month that has not happened yet is not a record of spend either
    if stored_month < this_month:
        return 0
    used = data.get("used")
    if isinstance(used, bool) or not isinstance(used, int) or used < 0:
        return None
    return used


def _atomic_write_private_text(path: Path, content: str) -> None:
    """Atomically replace a 0600 file via a sibling temp file, refusing symlinks."""
    if path.is_symlink():
        raise OSError(errno.ELOOP, f"refusing to write through a symlink: {path}")
    mkdir_private(path.parent)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(6)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            if hasattr(os, "fchmod"):
                os.fchmod(stream.fileno(), stat.S_IRUSR | stat.S_IWUSR)
            else:
                os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
            stream.write(content.encode("utf-8"))
        if path.is_symlink():
            raise OSError(errno.ELOOP, f"refusing to write through a symlink: {path}")
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


class SerpBudget:
    """Hard monthly search budget persisted in the workspace (never in the repo)."""

    def __init__(self, path: Path | None, cap: int, month: str | None = None,
                 remote_left: int | None = None) -> None:
        self.path, self.cap = path, cap
        self.month = month or utcnow().strftime("%Y-%m")
        self.used = 0
        self.remote_left = remote_left
        if path and (path.is_symlink() or path.exists()):
            used = None if path.is_symlink() else _load_used(path, self.month)
            if used is None:
                # Fail closed: a corrupt or symlinked file must not re-enable paid spend.
                print("serpapi-usage.json unreadable; assuming the monthly cap is spent (delete it to reset)",
                      file=sys.stderr)
                used = cap
            self.used = used

    @property
    def left(self) -> int:
        left = max(0, self.cap - self.used)
        if self.remote_left is not None:
            left = min(left, max(0, self.remote_left))
        return left

    def _locked_step(self, *, check_cap: bool) -> bool:
        if not self.path:
            if check_cap and self.left <= 0:
                return False
            self.used += 1
            if self.remote_left is not None:
                self.remote_left -= 1
            return True
        if self.path.is_symlink():
            raise OSError(errno.ELOOP, f"refusing to write through a symlink: {self.path}")
        mkdir_private(self.path.parent)
        lock_path = self.path.with_name(f".{self.path.name}.lock")
        if lock_path.is_symlink():
            raise OSError(errno.ELOOP, f"refusing symlink lock file: {lock_path}")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        lfd = os.open(lock_path, flags, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(lfd, fcntl.LOCK_EX)
            disk_used = 0
            if self.path.is_symlink():
                raise OSError(errno.ELOOP, f"refusing to write through a symlink: {self.path}")
            if self.path.exists():
                loaded = _load_used(self.path, self.month)
                if loaded is None:
                    self.used = self.cap
                    return False
                disk_used = loaded
            current = max(self.used, disk_used)
            if check_cap and (current >= self.cap or (self.remote_left is not None and self.remote_left <= 0)):
                self.used = current
                return False
            self.used = current + 1
            if self.remote_left is not None:
                self.remote_left -= 1
            _atomic_write_private_text(self.path, json.dumps({"month": self.month, "used": self.used}))
            return True
        finally:
            try:
                if fcntl is not None:
                    fcntl.flock(lfd, fcntl.LOCK_UN)
            finally:
                os.close(lfd)

    def reserve(self) -> bool:
        """Atomically check cap and reserve one search across concurrent processes."""
        return self._locked_step(check_cap=True)

    def spend(self) -> None:
        self._locked_step(check_cap=False)


def serpapi_monthly_cap(raw: str | None = None) -> int:
    raw = raw if raw is not None else os.environ.get("RYD_SERPAPI_MONTHLY_CAP", "")
    try:
        return max(0, int(raw)) if str(raw).strip() else SERPAPI_DEFAULT_MONTHLY_CAP
    except ValueError:
        return SERPAPI_DEFAULT_MONTHLY_CAP


def serpapi_account_left(api_key: str, *, opener: Any = None, timeout: float = 15.0) -> int | None:
    """Free account endpoint (does not consume a search). None if unavailable."""
    try:
        req = Request("https://serpapi.com/account.json?" + urlencode({"api_key": api_key}),
                      headers={"User-Agent": "remove-your-data"})
        with (opener or urlopen)(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for key in ("total_searches_left", "plan_searches_left"):
            if isinstance(data.get(key), int):
                return data[key]
    except Exception:
        return None
    return None


def display_safe(text: Any, limit: int = 300) -> str:
    """Make untrusted text safe to print: non-printable characters (controls, C1, bidi) become spaces."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(text))
    return " ".join(text.split())[:limit]


def serpapi_search(query: str, engine: str, api_key: str, *, timeout: float = 30.0,
                   opener: Any = None) -> list[dict[str, str]]:
    params = {"engine": engine, SERPAPI_QUERY_PARAM.get(engine, "q"): query, "api_key": api_key}
    req = Request(f"{SERPAPI_ENDPOINT}?{urlencode(params)}", headers={"User-Agent": "remove-your-data"})
    with (opener or urlopen)(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("error"):
        raise RuntimeError(display_safe(data["error"]))
    out = []
    for row in data.get("organic_results") or []:
        link = row.get("link") or ""
        if not safe_http_url(link):
            continue
        out.append({"engine": engine, "query": query, "url": display_safe(link, 2000).replace(" ", "%20"),
                    "title": display_safe(row.get("title") or ""),
                    "snippet": display_safe(row.get("snippet") or ""), "untrusted": True})
    return out


def _keep_url_matches(url: str, keep_urls: set[str], keep_url_schemeless: set[str]) -> bool:
    norm = normalize_ident("keep_url", url)
    if norm in keep_urls:
        return True
    if keep_url_schemeless:
        stripped = re.sub(r"^https?://", "", norm)
        if stripped in keep_url_schemeless:
            return True
    return False


def _keep_host_matches(host: str, keep_hosts: set[str]) -> bool:
    return bool(host) and (host in keep_hosts or any(host.endswith("." + kh) for kh in keep_hosts))


def serpapi_check(idents: list[dict[str, Any]], engines: list[str], *,
                  api_key: str | None = None, opener: Any = None,
                  budget: SerpBudget | None = None) -> list[dict[str, str]]:
    """Return result URLs+snippets across engines. No key -> empty list (graceful no-op)."""
    api_key = api_key if api_key is not None else os.environ.get("SERPAPI_API_KEY", "").strip()
    if not api_key:
        return []
    keep_hosts: set[str] = set()
    keep_urls: set[str] = set()
    keep_url_schemeless: set[str] = set()
    for r in idents:
        if r["kind"] == "keep_host":
            h = normalize_ident("keep_host", r["value"])
            if h:
                keep_hosts.add(h)
        elif r["kind"] == "keep_url":
            raw_val = (r.get("value") or "").strip()
            ku = normalize_ident("keep_url", raw_val)
            if ku:
                keep_urls.add(ku)
                if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", raw_val):
                    keep_url_schemeless.add(re.sub(r"^https?://", "", ku))
    results: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for query in serp_queries(idents):
        for engine in engines:
            if budget is not None:
                try:
                    allowed = budget.reserve()
                except OSError as exc:
                    print(f"# serpapi budget error: {display_safe(exc)}", file=sys.stderr)
                    return results
                if not allowed:
                    print(f"# serpapi monthly cap reached ({budget.used}/{budget.cap} used in "
                          f"{budget.month}); stopping. Raise RYD_SERPAPI_MONTHLY_CAP or wait "
                          "for next month.", file=sys.stderr)
                    return results
            try:
                rows = serpapi_search(query, engine, api_key, opener=opener)
            except Exception as exc:  # network/API errors must not break the loop
                print(f"# serpapi {engine} error: {display_safe(exc)}", file=sys.stderr)
                continue
            for row in rows:
                host = normalize_ident("keep_host", row["url"])
                if _keep_host_matches(host, keep_hosts) or _keep_url_matches(
                    row["url"], keep_urls, keep_url_schemeless
                ):
                    continue
                key = (row["engine"], row["url"])
                if key not in seen:
                    seen.add(key)
                    results.append(row)
    return results


def cmd_serp_check(args: argparse.Namespace) -> int:
    if not serpapi_enabled(args.serpapi):
        print("# serp-check: off (opt in with --serpapi or RYD_SERP_PROVIDER=serpapi, "
              "and set SERPAPI_API_KEY)", file=sys.stderr)
        return 0
    db = args.workspace / "takedown.db"
    with connect(db, readonly=True) as con:
        settings = get_settings(con)
        if is_paused(settings):
            print("# paused=1", file=sys.stderr)
            return 0
        if settings.get("anonymity_mode") == "max" and not args.allow_max:
            print("# anonymity_mode=max: not sending names to SerpApi (pass --allow-max "
                  "only if the person said yes)", file=sys.stderr)
            return 0
        people = list_people(con)
        primary = next((p for p in people if p.get("relationship") == "self"), None)
        if primary is None or not primary.get("intake_complete", 0):
            print("# serp-check: primary intake is not finished yet; run intake-complete first",
                  file=sys.stderr)
            return 1
        if args.person_id is not None:
            targets = [p for p in people if p["id"] == args.person_id]
            if not targets:
                print(f"no person {args.person_id} in this workspace", file=sys.stderr)
                return 1
        else:
            targets = people
        runnable: list[dict[str, Any]] = []
        for person in targets:
            if person.get("deceased"):
                print(
                    f"# skip person #{person['id']} (deceased: memorial/executor path; "
                    "living-person opt-outs and CA DROP do not apply)",
                    file=sys.stderr,
                )
                continue
            if not search_eligible(person):
                continue
            if person.get("anonymity_mode") == "max" and not args.allow_max:
                print(f"# skip person #{person['id']} (anonymity_mode=max: not sending "
                      "names to SerpApi; pass --allow-max only if they said yes)", file=sys.stderr)
                continue
            runnable.append(person)
        if not runnable:
            return 0
        engines = serpapi_engines(args.engines)
        api_key = os.environ.get("SERPAPI_API_KEY", "").strip()
        budget = SerpBudget(args.workspace / SERPAPI_USAGE_FILE, serpapi_monthly_cap(),
                            remote_left=serpapi_account_left(api_key))
        print(f"# serpapi budget: {budget.left} left this month (cap {budget.cap}, "
              f"used {budget.used})", file=sys.stderr)
        for person in runnable:
            for row in serpapi_check(list_idents(con, person["id"]), engines, api_key=api_key, budget=budget):
                row["person_id"] = person["id"]
                print(json.dumps(row, ensure_ascii=False))
    return 0


def load_landscape(con: sqlite3.Connection, person_id: int | None) -> dict[str, Any]:
    """Aggregate recorded status observations, never infer geography or history."""
    current = {code: {"exposed": 0, "gone": 0} for code in REGION_CODES}
    history: list[dict[str, Any]] = []
    result = {"current": current, "history": history}
    if person_id is None:
        return result
    # Read-only exports of an older workspace still have a useful current view.
    region_sql = (
        "b.operator_region" if "operator_region" in table_cols(con, "broker")
        else "'UNKNOWN'"
    )
    for row in con.execute(
        f"""
        SELECT {region_sql} AS region, l.status, COUNT(*) AS n
        FROM listing l LEFT JOIN broker b ON b.id = l.broker_id
        WHERE l.person_id = ? GROUP BY region, l.status
        """, (person_id,),
    ):
        region = row["region"] if row["region"] in REGION_CODES else "UNKNOWN"
        current[region]["gone" if row["status"] == "gone" else "exposed"] += row["n"]
    if not table_cols(con, "listing_status_event"):
        return result
    events = []
    for row in con.execute(
        f"""
        SELECT e.id, e.listing_id, e.status, e.occurred_at_utc,
               {region_sql} AS region
        FROM listing_status_event e
        JOIN listing l ON l.id = e.listing_id
        LEFT JOIN broker b ON b.id = l.broker_id
        WHERE l.person_id = ?
        """, (person_id,),
    ):
        at = parse_utc(row["occurred_at_utc"])
        # Malformed workspace text is not a timestamp and must not reach JSON.
        if at is not None:
            events.append((at, row["id"], row))
    events.sort(key=lambda event: (event[0], event[1]))
    counts = {code: {"exposed": 0, "gone": 0} for code in REGION_CODES}
    states: dict[int, tuple[str, str]] = {}
    for index, (at, _, row) in enumerate(events):
        region = row["region"] if row["region"] in REGION_CODES else "UNKNOWN"
        status = "gone" if row["status"] == "gone" else "exposed"
        previous = states.get(row["listing_id"])
        if previous:
            counts[previous[0]][previous[1]] -= 1
        counts[region][status] += 1
        states[row["listing_id"]] = (region, status)
        # Simultaneous observations form one frame, never transient fake spikes.
        if index + 1 == len(events) or events[index + 1][0] != at:
            history.append({
                "at": at.isoformat().replace("+00:00", "Z"),
                "counts": {code: values.copy() for code, values in counts.items()},
            })
    return result


def load_report(
    con: sqlite3.Connection, person_id: int | None = None, *, fallback: bool = False
) -> dict[str, Any]:
    """`fallback`: an unknown person_id selects the default person (pages), not nobody (landscape)."""
    people = list_people(con)
    person = None
    if person_id is not None:
        person = next((p for p in people if p["id"] == person_id), None)
    if person is None and people and (person_id is None or fallback):
        person = next((p for p in people if p.get("relationship") == "self"), people[0])
    now = utcnow()
    counts = {status: 0 for status in STATUSES}
    total = 0
    pid = person["id"] if person else None
    if pid:
        for row in con.execute(
            "SELECT status, COUNT(*) AS n FROM listing WHERE person_id = ? GROUP BY status",
            (pid,),
        ):
            counts[row["status"]] = row["n"]
            total += row["n"]
    clocks_sql = """
        SELECT
          c.id, c.kind, c.legal_basis, c.started_at_utc, c.due_at_utc,
          c.status, c.notes, b.name AS broker, l.url AS listing_url
        FROM clock c
        LEFT JOIN listing l ON l.id = c.listing_id
        LEFT JOIN broker b ON b.id = COALESCE(c.broker_id, l.broker_id)
    """
    clocks_sql += " WHERE c.person_id = ?"
    clock_args: tuple[Any, ...] = (pid,)
    clocks_sql += " ORDER BY COALESCE(julianday(c.due_at_utc), 1e18) ASC, c.due_at_utc ASC"
    clocks = [dict(row) for row in con.execute(clocks_sql, clock_args)]
    open_clocks = []
    overdue = []
    for clock in clocks:
        due = parse_utc(clock["due_at_utc"])
        clock["overdue"] = bool(
            clock["status"] in ("open", "overdue")
            and due is not None
            and due <= now
        ) or (clock["status"] == "overdue" and due is None)  # unparseable date: trust the stored status
        if clock["status"] in ("open", "overdue"):
            open_clocks.append(clock)
            if clock["overdue"]:
                overdue.append(clock)
    _max_dt = datetime.max.replace(tzinfo=timezone.utc)
    open_clocks.sort(key=lambda c: (parse_utc(c["due_at_utc"]) is None, parse_utc(c["due_at_utc"]) or _max_dt))
    overdue.sort(key=lambda c: (parse_utc(c["due_at_utc"]) is None, parse_utc(c["due_at_utc"]) or _max_dt))
    listings: list[dict[str, Any]] = []
    leftovers: list[dict[str, Any]] = []
    emails: list[dict[str, Any]] = []
    log: list[dict[str, Any]] = []
    if pid:
        listings = [
            dict(row)
            for row in con.execute(
                """
                SELECT
                  l.id, l.url, l.status, l.found_via, l.pii_shown, l.request_id,
                  l.updated_at_utc, b.name AS broker
                FROM listing l
                LEFT JOIN broker b ON b.id = l.broker_id
                WHERE l.person_id = ?
                ORDER BY
                  CASE l.status
                    WHEN 'blocked' THEN 0
                    WHEN 'leftover' THEN 1
                    WHEN 'pending_verify' THEN 2
                    WHEN 'pending_drop' THEN 3
                    WHEN 'found' THEN 4
                    WHEN 'filed' THEN 5
                    ELSE 6
                  END,
                  l.updated_at_utc DESC
                """,
                (pid,),
            )
        ]
        leftovers = [
            dict(row)
            for row in con.execute(
                """
                SELECT
                  lo.id, lo.why, lo.next_step, lo.updated_at_utc,
                  l.url, l.status, b.name AS broker
                FROM leftover lo
                JOIN listing l ON l.id = lo.listing_id
                LEFT JOIN broker b ON b.id = l.broker_id
                WHERE lo.open = 1 AND l.person_id = ?
                ORDER BY lo.updated_at_utc DESC
                """,
                (pid,),
            )
        ]
        emails = [
            dict(row)
            for row in con.execute(
                """
                SELECT mailbox, from_domain, subject, received_at_utc,
                       had_code_or_link, handled, l.url AS listing_url
                FROM email_event e
                LEFT JOIN listing l ON l.id = e.listing_id
                WHERE e.person_id = ?
                ORDER BY received_at_utc DESC
                LIMIT 50
                """,
                (pid,),
            )
        ]
        log = [
            dict(row)
            for row in con.execute(
                """
                SELECT occurred_at_utc, occurred_at_local, actor, person,
                       broker, listing_url, action, channel, request_id,
                       result, evidence_path
                FROM v_evidence_chronology
                WHERE person_id = ?
                ORDER BY occurred_at_utc DESC
                LIMIT 200
                """,
                (pid,),
            )
        ]
    unhandled_mail = 0
    if pid:
        unhandled_mail = con.execute(
            "SELECT COUNT(*) FROM email_event WHERE person_id = ? AND handled = 0",
            (pid,),
        ).fetchone()[0]
    drop_filed = bool(person and person.get("drop_filed"))
    next_due = None
    for clock in open_clocks:
        due = parse_utc(clock["due_at_utc"])
        if due and (next_due is None or due < next_due):
            next_due = due
    idents = list_idents(con, pid) if pid else []
    settings = get_settings(con)
    today = _reply_module().person_today(person.get("timezone")) if person else local_today()
    household = _household_summary(con, people, pid, now, today)
    primary = next((p for p in people if p.get("relationship") == "self"), None)
    primary_ready = bool(primary and primary.get("intake_complete", 0))
    empty_queue = {
        "as_of": today.isoformat(),
        "counts": {"needs_you": 0, "waiting": 0, "overdue": 0, "gone": 0},
        "groups": {"needs_you": [], "waiting": [], "overdue": [], "gone": []},
        "items": [],
    }
    broker_optout_urls = {
        str(r["name"]): str(r["optout_url"]).strip()
        for r in con.execute(
            "SELECT name, optout_url FROM broker WHERE optout_url IS NOT NULL AND trim(optout_url) != ''"
        )
        if r["name"] and safe_http_url(r["optout_url"])
    }
    # Local loopback-only map of persisted, hash-verified drafts awaiting human approval.
    # Never copied into public_queue, recap, report cards, hero shots, remote preview, or static exports.
    local_drafts: dict[int, dict[str, str]] = {}
    if pid is not None and table_cols(con, "broker_case"):
        rr = _reply_module()
        for row in con.execute(
            """
            SELECT id, draft_kind, draft_text, draft_sha256, due_basis
            FROM broker_case
            WHERE person_id = ? AND draft_status = 'awaiting_approval' AND draft_text IS NOT NULL
            """,
            (pid,),
        ):
            text = str(row["draft_text"] or "")
            if text and rr.sha256_text(text) == (row["draft_sha256"] or ""):
                kind = str(row["draft_kind"] or "")
                local_drafts[int(row["id"])] = {
                    "draft_kind": kind,
                    "draft_text": text,
                    "draft_note": rr.draft_note(kind, str(row["due_basis"] or "")) or "",
                }
    return {
        "generated_at": utc_iso(now),
        "person": person,
        "people": people,
        "household": household,
        "identifiers": idents,
        "pack": scan_pack(idents) if primary_ready and person and search_eligible(person) else [],
        "settings": settings,
        "counts": counts,
        "total": total,
        "landscape": load_landscape(con, pid),
        "open_clocks": open_clocks,
        "overdue": overdue,
        "listings": listings,
        "leftovers": leftovers,
        "emails": emails,
        "log": log,
        "drop_filed": drop_filed,
        "next_due": utc_iso(next_due) if next_due else None,
        "unhandled_mail": unhandled_mail,
        "broker_optout_urls": broker_optout_urls,
        "local_drafts": local_drafts,
        # The person's calendar day, the same one `next` plans with, not the UTC date.
        "queue": _safe_queue(con, pid, today) if pid is not None else empty_queue,
        "sample": bool(
            (con.execute("SELECT value FROM config WHERE key = 'sample'").fetchone() or [None])[0]
            not in (None, "0", "")
        ),
        "pending_public": counts["pending_verify"]
        + counts["pending_drop"]
        + counts["filed"]
        + counts["found"]
        + counts["leftover"]
        + counts["blocked"],
    }


def _household_summary(
    con: sqlite3.Connection,
    people: list[dict[str, Any]],
    focus_id: int | None,
    now: datetime,
    today: date,
) -> list[dict[str, Any]]:
    """Privacy-safe per-person status counters for other roster members (no names/PII)."""
    out: list[dict[str, Any]] = []
    for p in people:
        other_id = int(p["id"])
        if other_id == focus_id:
            continue
        l_counts = {status: 0 for status in STATUSES}
        for row in con.execute(
            "SELECT status, COUNT(*) AS n FROM listing WHERE person_id = ? GROUP BY status",
            (other_id,),
        ):
            if row["status"] in l_counts:
                l_counts[row["status"]] = int(row["n"])
        overdue_clocks = 0
        for row in con.execute(
            "SELECT status, due_at_utc FROM clock WHERE person_id = ? AND status IN ('open', 'overdue')",
            (other_id,),
        ):
            due = parse_utc(row["due_at_utc"])
            if (due is not None and due <= now) or (row["status"] == "overdue" and due is None):
                overdue_clocks += 1
        unhandled = int(
            con.execute(
                "SELECT COUNT(*) FROM email_event WHERE person_id = ? AND handled = 0",
                (other_id,),
            ).fetchone()[0]
        )
        p_today = _reply_module().person_today(p.get("timezone")) if p.get("timezone") else today
        is_deceased = bool(p.get("deceased", 0))
        q_counts = {} if is_deceased else ((_safe_queue(con, other_id, p_today) or {}).get("counts") or {})
        out.append({
            "id": other_id,
            "relationship": p.get("relationship") or "other",
            "active": bool(p.get("active", 1)),
            "deceased": is_deceased,
            "consent_ok": consent_ok(p.get("consent_basis")),
            "intake_complete": bool(p.get("intake_complete", 0)),
            "needs_drop": bool(
                not is_deceased
                and (p.get("residency_country") or "US").upper() == "US"
                and (p.get("residency_region") or "").upper() == "CA"
                and not p.get("drop_filed")
            ),
            "listings_total": sum(l_counts.values()),
            "listings_gone": l_counts["gone"],
            "listings_blocked": l_counts["blocked"] + l_counts["leftover"],
            "overdue_clocks": 0 if is_deceased else overdue_clocks,
            "needs_you": int(q_counts.get("needs_you", 0)),
            "overdue_cases": int(q_counts.get("overdue", 0)),
            "waiting_cases": int(q_counts.get("waiting", 0)),
            "unhandled_mail": 0 if is_deceased else unhandled,
        })
    return out


def _reply_module():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import ryd_reply  # noqa: PLC0415
    return ryd_reply


def _safe_queue(con: sqlite3.Connection, person_id: int | None, today: date) -> dict[str, Any]:
    """Read-only what's-next groups. Missing tables (old snapshots) or bad rows yield an empty queue."""
    try:
        return _reply_module().public_queue(
            _reply_module().build_queue(con, today=today, person_id=person_id)
        )
    except (sqlite3.Error, ValueError, TypeError):
        return {
            "as_of": today.isoformat(),
            "counts": {"needs_you": 0, "waiting": 0, "overdue": 0, "gone": 0},
            "groups": {"needs_you": [], "waiting": [], "overdue": [], "gone": []},
            "items": [],
        }


def cadence_label(hours: Any) -> str:
    if hours is None or isinstance(hours, bool):
        return "—"
    try:
        h = int(hours)
    except (TypeError, ValueError):
        return "—"
    if h <= 0:
        return "—"
    if h % 24 == 0:
        days = h // 24
        return f"every {days}d"
    return f"every {h}h"


def pill(status: Any) -> str:
    text = _as_text(status)
    return f'<span class="pill {escape(text)}">{escape(text.replace("_", " "))}</span>'


def cell(value: Any, url: bool = False) -> str:
    if value is None or value == "":
        return "<td class='empty'>—</td>"
    text = str(value)
    if url and isinstance(value, str) and safe_http_url(value):
        return (
            f'<td><a href="{escape(text, quote=True)}" rel="noreferrer noopener">'
            f"{escape(text)}</a></td>"
        )
    return f"<td>{escape(text)}</td>"


def safe_http_url(value: str) -> bool:
    if not isinstance(value, str):  # a BLOB url is shown as text, never linked
        return False
    try:
        parsed = urlparse(value.strip())
        return parsed.scheme.lower() in ("http", "https") and bool(parsed.hostname)
    except ValueError:  # e.g. "http://[::1" -> Invalid IPv6 URL; show it unlinked
        return False


def table(headers: list[str], rows: list[list[str]]) -> str:
    if not rows:
        return '<p class="muted">None.</p>'
    head = "".join(f"<th>{escape(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(cols) + "</tr>" for cols in rows)
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def human_delta(iso: str | None, now: datetime) -> str:
    """One implementation, shared with the recap in ryd_report.py."""
    return _report_module().human_delta(iso, now)


def status_bar(counts: dict[str, int], total: int) -> str:
    if not total:
        return '<div class="bar"></div>'
    pending = (
        counts["pending_verify"]
        + counts["pending_drop"]
        + counts["filed"]
        + counts["found"]
    )
    parts = []
    for key, n in (
        ("gone", counts["gone"]),
        ("pending", pending),
        ("leftover", counts["leftover"]),
        ("blocked", counts["blocked"]),
    ):
        if n:
            parts.append(
                f'<span class="seg {key}" style="width:{100.0 * n / total:.2f}%"></span>'
            )
    return '<div class="bar">' + "".join(parts) + "</div>"


def _as_text(value: Any) -> str:
    """A stored value as display text; SQLite can hand back a BLOB (bytes) or a number."""
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def listing_cards(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return '<p class="none">No listings yet.</p>'
    bits = ['<div class="list">']
    for row in rows:
        status = _as_text(row["status"])
        broker = escape(_as_text(row["broker"]) or "Unknown")
        url = _as_text(row["url"])
        meta = " · ".join(
            _as_text(part) for part in (row.get("pii_shown"), row.get("request_id")) if part
        )
        if safe_http_url(url):
            url_html = (
                f'<a class="item-url" href="{escape(url, quote=True)}" '
                f'rel="noreferrer noopener">{escape(url)}</a>'
            )
        else:
            url_html = f'<span class="item-url">{escape(url)}</span>'
        bits.append(
            f'<article class="item {escape(status)}">'
            f'<span class="rail"></span><div class="item-body">'
            f'<div class="item-head"><strong>{broker}</strong>{pill(status)}</div>'
            f'{url_html}'
            f'<div class="item-meta">{escape(meta) if meta else " "}</div>'
            f"</div></article>"
        )
    bits.append("</div>")
    return "".join(bits)

def people_nav(people: list[dict[str, Any]], selected_id: int | None, current: str) -> str:
    if not people:
        return ""
    bits = ['<nav class="people" aria-label="People">']
    for person in people:
        on = " on" if selected_id == person["id"] else ""
        skip = ""
        if not consent_ok(person.get("consent_basis")) or not person.get("active", 1) or person.get("deceased"):
            skip = " skip"
        base = {"roster": "/roster", "landscape": "/landscape"}.get(current, "/")
        href = f"{base}?p={person['id']}"
        rel = _as_text(person.get("relationship") or "self")
        rel_label = RELATIONSHIP_LABELS.get(rel, rel)
        bits.append(
            f'<a class="who{on}{skip}" href="{href}">{escape(_as_text(person.get("legal_name")))}'
            f"<em>{escape(rel_label)}</em></a>"
        )
    extra = " on" if (current == "roster" and selected_id is None) else ""
    bits.append(f'<a class="who add{extra}" href="/roster">+ family</a>')
    bits.append("</nav>")
    return "".join(bits)


def ident_line(idents: list[dict[str, Any]]) -> str:
    bits = []
    for row in idents:
        if not row.get("scan", 1):
            continue
        if row["kind"] in ("name", "dob") or row["kind"] in KEEP_KINDS or row["kind"] not in IDENT_KINDS:
            continue
        bits.append(f'{row["kind"]} {row["value"]}')
    if not bits:
        return ""
    return '<p class="sub idents">' + escape(" · ".join(bits[:8])) + "</p>"


def render_html(
    report: dict[str, Any],
    *,
    live: bool,
    hero: bool = False,
    flash: str = "",
    remote_preview: bool = False,
) -> str:
    person = report["person"]
    now = parse_utc(report["generated_at"]) or utcnow()
    name = _as_text(person.get("legal_name")) if person else "Takedown report"
    title = f"{name} — takedown report"
    residency = "—"
    cadence = "—"
    anonymity = "—"
    if person:
        residency = ", ".join(
            _as_text(part)
            for part in (person.get("residency_region"), person.get("residency_country"))
            if part
        )
        if residency == "CA, US":
            residency = "California"
        cadence = cadence_label(person.get("cadence_hours"))
        anonymity = _as_text(person.get("anonymity_mode")) or "—"
    counts = report["counts"]
    still = report.get("pending_public") or 0
    next_clock = (report["overdue"] or report["open_clocks"] or [None])[0]
    pulse_cls = "danger" if report["overdue"] else "ok"
    if next_clock:
        pulse_big = human_delta(next_clock["due_at_utc"], now)
        pulse_note = " · ".join(
            part
            for part in (
                _as_text(next_clock.get("broker")),
                _as_text(next_clock.get("kind")).replace("_", " "),
                _as_text(next_clock.get("notes")),
            )
            if part
        )
    else:
        pulse_big = "No clocks"
        pulse_note = "File a listing to start the legal timer."
    settings = report.get("settings") or dict(SETTINGS_DEFAULTS)
    show_drafts = bool(live and not hero and not remote_preview)
    has_drafts = bool(show_drafts and (report.get("local_drafts") or {}))
    try:
        refresh_s = int(settings.get("refresh_seconds") or "30")
    except (TypeError, ValueError):
        refresh_s = 30
    refresh = (
        f'<meta http-equiv="refresh" content="{refresh_s}">'
        if live and not hero and not has_drafts and refresh_s > 0
        else ""
    )
    pq = f"?p={person['id']}" if person else ""
    links = (
        f'<a href="/roster{pq}">roster</a> · <a href="/export.csv{pq}">CSV</a> · '
        f'<a href="/report.html{pq}">snapshot</a> {GEAR_LINK}'
        f'<a href="/landscape{pq}">Privacy landscape</a> '
        if live
        else "<span>snapshot</span>"
    )
    who = "" if hero or not live else people_nav(
        report.get("people") or [],
        person["id"] if person else None,
        "report",
    )
    # Identifiers stay off the hero shot and off every static export (live=False); only the local live page shows them.
    scans = "" if (hero or not live) else ident_line(report.get("identifiers") or [])
    paused = is_paused(settings)
    pause_banner = (
        '<div class="callout"><strong>Routine paused.</strong>'
        "<span>The agent should not search or file until you unpause in Settings.</span></div>"
        if paused and not hero
        else ""
    )
    flash_html = (
        f'<p class="callout"><strong>{escape(flash)}</strong></p>'
        if flash and live and not hero
        else ""
    )
    sample_chip = (
        '<span class="chip sample">sample</span>'
        if report.get("sample") and not hero
        else ""
    )
    is_deceased = bool(person and person.get("deceased"))
    is_ca = bool(
        person
        and not is_deceased
        and (person.get("residency_country") or "US").upper() == "US"
        and (person.get("residency_region") or "").upper() == "CA"
    )
    is_fl = bool(
        person
        and not is_deceased
        and (person.get("residency_country") or "US").upper() == "US"
        and (person.get("residency_region") or "").upper() == "FL"
    )
    if is_deceased:
        drop_tag = '<span class="tag">deceased · memorial/executor path</span>'
    elif report["drop_filed"]:
        drop_tag = '<span class="tag drop">DROP filed</span>'
    elif is_ca:
        drop_tag = '<span class="tag">DROP not filed</span>'
    elif is_fl:
        drop_tag = '<span class="tag">FL narrow law · voluntary requests by default</span>'
    else:
        drop_tag = ""
    deceased_banner = (
        '<div class="callout"><strong>Deceased relative (memorial / executor path).</strong>'
        "<span>Living-person opt-outs, CA DROP, and state privacy requests do not apply. "
        "Use each broker's own memorial or executor process instead (many accept an obituary "
        "link or a brief privacy-team email without full probate paperwork).</span></div>"
        if is_deceased and not hero
        else ""
    )
    empty_tag = ""
    if not person:
        empty_tag = '<span class="tag">awaiting intake</span>'
    callout = ""
    if report["overdue"]:
        first = report["overdue"][0]
        callout = (
            '<div class="callout"><strong>'
            f'{len(report["overdue"])} overdue clock'
            f'{"s" if len(report["overdue"]) != 1 else ""}</strong>'
            f'<span>{escape(_as_text(first.get("broker")))} · '
            f'{escape(_as_text(first.get("kind")).replace("_", " "))} · '
            f'{escape(_as_text(first.get("notes")) or human_delta(first["due_at_utc"], now))}'
            "</span></div>"
        )
    clock_rows = [
        [
            cell(human_delta(c["due_at_utc"], now)),
            f"<td>{pill('overdue' if c['overdue'] else c['status'])}</td>",
            cell(c["kind"]),
            cell(c["broker"]),
            cell(c["notes"]),
        ]
        for c in report["open_clocks"]
    ]
    leftover_rows = [
        [
            cell(row["broker"]),
            cell(row["url"], url=True),
            cell(row["why"]),
            cell(row["next_step"]),
        ]
        for row in report["leftovers"]
    ]
    mail_rows = [
        [
            cell(row["received_at_utc"]),
            f"<td>{pill('open' if not row['handled'] else 'done')}</td>",
            cell(row["from_domain"]),
            cell(row["subject"]),
            cell(row["listing_url"], url=True),
        ]
        for row in report["emails"]
    ]
    log_rows = [
        [
            cell(row["occurred_at_utc"]),
            cell(row["actor"]),
            cell(row["broker"]),
            cell(row["action"]),
            cell(row["result"]),
            cell(row["listing_url"], url=True),
        ]
        for row in report["log"]
    ]
    css = (Path(__file__).resolve().parent / "dashboard.css").read_text(
        encoding="utf-8"
    )
    body_cls = "shot" if hero else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{THEME_BOOT}
{refresh}
<title>{escape(title)}</title>
<style>{css}</style>
</head>
<body class="{body_cls}">
<div class="shell">
  <nav class="top" aria-label="Workspace">
    <div class="brand"><span class="mark"></span>remove-your-data</div>
    <div class="top-meta">
      {sample_chip}
      <span class="chip">127.0.0.1</span>
      <span>{escape(report["generated_at"])}</span>
      {links}
      {THEME_CTRL}
    </div>
  </nav>
  {who}
  {pause_banner}
  {flash_html}
  <section class="masthead">
    <div>
      <p class="eyebrow">Subject</p>
      <h1>{escape(name)}</h1>
      <p class="sub">{escape(residency)} · {escape(anonymity)} · {escape(cadence)}</p>
      {scans}
      <div class="tags">{drop_tag}{empty_tag}</div>
    </div>
    <div class="panel">
      <p class="eyebrow">Indexed listings</p>
      <p class="big"><b>{counts["gone"]}</b><span> gone</span> &nbsp;<b>{still}</b><span> still public</span></p>
      {status_bar(counts, report["total"])}
      <div class="legend">
        <span><i class="gone"></i>gone {counts["gone"]}</span>
        <span><i class="pending"></i>pending {counts["pending_verify"] + counts["pending_drop"] + counts["filed"] + counts["found"]}</span>
        <span><i class="leftover"></i>leftover {counts["leftover"]}</span>
        <span><i class="blocked"></i>blocked {counts["blocked"]}</span>
      </div>
    </div>
    <div class="panel {pulse_cls}">
      <p class="eyebrow">Next clock</p>
      <p class="big">{escape(pulse_big)}</p>
      <p class="pulse-note">{escape(pulse_note)}</p>
    </div>
  </section>
  {deceased_banner}
  {callout}
  <h2>What's next</h2>
  {_next_html(report, show_drafts=show_drafts)}
  <h2>Listings</h2>
  {listing_cards(report["listings"])}
  <div class="below">
    <h2>Open clocks</h2>
    {table(["Due", "Status", "Kind", "Broker", "Notes"], clock_rows)}
    <h2>Leftovers</h2>
    {table(["Broker", "URL", "Why", "Next step"], leftover_rows)}
    <h2>Mail</h2>
    {table(["Received UTC", "Status", "From", "Subject", "Listing"], mail_rows)}
    <h2>Evidence chronology</h2>
    {table(["UTC", "Actor", "Broker", "Action", "Result", "URL"], log_rows)}
  </div>
  <footer>Apache-2.0 · local legal log · not legal advice · do not bind this to a public interface</footer>
</div>
</body>
</html>
"""


def _needs_you_coaching(row: dict[str, Any]) -> str:
    """One plain, reassuring sentence explaining what to do next on a dashboard item."""
    rcls = row.get("reply_class")
    status = row.get("status")
    if rcls == "verify_link":
        return (
            "Open your email inbox and click the broker's confirmation link only if it points to the "
            "broker's real website. Skip shortened or unfamiliar links."
        )
    if rcls == "use_form":
        return (
            "This broker asks you to submit their short web form directly. Use the official opt-out "
            "page below, then tell your assistant when it is done."
        )
    if rcls == "needs_id":
        return (
            "They asked for a government ID copy. Do not upload a driver's license or passport; ask "
            "your assistant for a safer privacy reply or alternate path."
        )
    if rcls == "needs_more_info":
        return (
            "They asked for extra details to locate your record. Share only details already visible "
            "on the public listing, nothing extra."
        )
    if rcls == "bounced":
        return (
            "That email address bounced. Use their official opt-out form below or ask your assistant "
            "for a working contact path."
        )
    if rcls == "no_record":
        return (
            "They said they found no record, which does not prove the listing is gone. Recheck the "
            "public page before marking it finished."
        )
    if rcls == "refused":
        return (
            "They pushed back on the request. Review the appeal or next step with your assistant; "
            "nothing is sent until you approve it."
        )
    if status == "claimed_removed":
        return (
            "The broker says your listing is removed. Wait for the recheck date to confirm the public "
            "page is actually gone."
        )
    if rcls == "unknown":
        return (
            "Their reply was unclear. Paste it or share a screenshot with your assistant to decide "
            "the next move together."
        )
    if row.get("draft_ready"):
        return "A follow-up letter is ready for your review. Nothing is sent until you approve and send it."
    if row.get("bucket") == "needs_you":
        return "Review this item with your assistant so we can pick the cleanest next step."
    return ""


def _next_html(report: dict[str, Any], *, show_drafts: bool = False) -> str:
    """Local dashboard groups with plain-English coaching, official opt-out links, and loopback draft review."""
    queue = report.get("queue") or {}
    counts = queue.get("counts") or {}
    groups = queue.get("groups") or {}
    optout_urls = report.get("broker_optout_urls") or {}
    local_drafts = (report.get("local_drafts") or {}) if show_drafts else {}
    pid = (report.get("person") or {}).get("id")
    summary = (
        f"{int(counts.get('needs_you', 0))} need you · "
        f"{int(counts.get('waiting', 0))} waiting on a broker · "
        f"{int(counts.get('overdue', 0))} overdue case{'' if int(counts.get('overdue', 0)) == 1 else 's'} · "
        f"{int(counts.get('gone', 0))} confirmed gone"
    )
    labels = (
        ("needs_you", "Needs you"),
        ("waiting", "Waiting on broker"),
        ("overdue", "Overdue"),
        ("gone", "Confirmed gone"),
    )
    blocks = [f"<p>{escape(summary)}. Nothing is sent automatically.</p>"]
    any_draft_rendered = False
    for key, label in labels:
        rows = groups.get(key) or []
        body = []
        for row in rows[:8]:
            due = row.get("due_in") or ""
            action = row.get("action") or ""
            broker = row.get("broker") or ""
            flag = "draft ready" if row.get("draft_ready") else ""
            headline = " · ".join(part for part in (broker, action, due, flag) if part)
            verdict = row.get("link_verdict") or ""
            verdict_html = ""
            if verdict:
                vcls = "done" if verdict.startswith("verified") else "overdue" if verdict.startswith("do not open") else "open"
                verdict_html = f' <span class="pill {vcls}">{escape(verdict)}</span>'
            coach = _needs_you_coaching(row) if key in ("needs_you", "overdue") or row.get("status") == "claimed_removed" else ""
            coach_html = f'<p class="next-coach">{escape(coach)}</p>' if coach else ""
            link_html = ""
            if key == "needs_you" and broker in optout_urls and safe_http_url(optout_urls[broker]):
                official = optout_urls[broker]
                link_html = (
                    f'<a class="next-link" href="{escape(official, quote=True)}" '
                    f'rel="noreferrer noopener">Open official opt-out page</a>'
                )
            draft_html = ""
            cid = row.get("case_id")
            if show_drafts and cid is not None and int(cid) in local_drafts:
                draft = local_drafts[int(cid)]
                dkind = draft.get("draft_kind") or ""
                dlabel = DRAFT_KIND_LABELS.get(dkind, dkind.replace("_", " ") or "letter")
                dnote = draft.get("draft_note") or ""
                dtext = draft.get("draft_text") or ""
                note_html = f'<p class="draft-note">{escape(dnote)}</p>' if dnote else ""
                pid_input = f'<input type="hidden" name="person_id" value="{int(pid)}">' if pid else ""
                draft_html = (
                    '<details class="draft-box">'
                    f"<summary>Review &amp; approve {escape(dlabel)}</summary>"
                    f"{note_html}"
                    f'<textarea class="draft-text" readonly rows="10" '
                    f'aria-label="Draft {escape(dlabel)} for {escape(broker)}">{escape(dtext)}</textarea>'
                    '<div class="draft-actions">'
                    '<button type="button" class="draft-copy" data-copy-draft="1">Copy letter</button>'
                    '<form method="post" action="/mark-sent" class="inline">'
                    f'<input type="hidden" name="case_id" value="{int(cid)}">'
                    f'<input type="hidden" name="step" value="{escape(dkind, quote=True)}">'
                    f"{pid_input}"
                    '<button type="submit">I sent this letter</button>'
                    "</form></div></details>"
                )
                any_draft_rendered = True
            body.append(
                f'<li><div class="next-row"><span>{escape(headline)}</span>{verdict_html}</div>'
                f"{coach_html}{link_html}{draft_html}</li>"
            )
        if not body:
            body.append('<li class="muted">None.</li>')
        extra = len(rows) - 8
        if extra > 0:
            body.append(f'<li class="muted">+{extra} more</li>')
        blocks.append(f'<h3>{escape(label)}</h3><ul class="next-list">{"".join(body)}</ul>')
    if any_draft_rendered:
        blocks.append(
            "<script>(function(){document.querySelectorAll('[data-copy-draft]').forEach(function(btn){"
            "btn.addEventListener('click',function(){var box=btn.closest('.draft-box');"
            "var ta=box&&box.querySelector('textarea');if(!ta)return;"
            "function done(){btn.textContent='Copied';setTimeout(function(){btn.textContent='Copy letter';},2000);}"
            "if(navigator.clipboard&&navigator.clipboard.writeText){"
            "navigator.clipboard.writeText(ta.value).then(done).catch(function(){ta.select();document.execCommand('copy');done();});"
            "}else{ta.select();document.execCommand('copy');done();}});});})();</script>"
        )
    return "\n".join(blocks)


def script_json(value: Any) -> str:
    """JSON inside a script element is raw text, not HTML-entity escaped."""
    return (
        json.dumps(value, ensure_ascii=True, separators=(",", ":"))
        .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    )


def render_landscape(report: dict[str, Any]) -> str:
    data = report["landscape"]
    person = report["person"]
    markers, rows = [], []
    peak = max(
        (counts["exposed"] for frame in data["history"] for counts in frame["counts"].values()),
        default=0,
    )
    peak = max(peak, max(counts["exposed"] for counts in data["current"].values()), 1)
    for code, label, (x, y) in zip(REGION_CODES, REGION_LABELS, REGION_ANCHORS, strict=True):
        counts = data["current"][code]
        exposed, gone = counts["exposed"], counts["gone"]
        radius = 32 * (exposed / peak) ** 0.5
        markers.append(
            f'<g data-region="{code}"><circle class="landscape-marker" '
            f'cx="{x}" cy="{y}" r="{radius:g}">'
            f'<title>{label}: {exposed} exposed, {gone} gone</title></circle>'
            f'<text x="{x}" y="{y + 45}">{code}</text></g>'
        )
        rows.append(
            f'<tr data-region="{code}"><th scope="row">{label}</th>'
            f'<td class="exposed">{exposed}</td><td class="gone">{gone}</td></tr>'
        )
    assets = SCHEMA.parent
    return Template((assets / "landscape.html").read_text(encoding="utf-8")).substitute(
        css=(assets / "dashboard.css").read_text(encoding="utf-8"),
        theme_boot=THEME_BOOT,
        theme_ctrl=THEME_CTRL,
        people_nav=people_nav(
            report["people"], person["id"] if person else None, "landscape"
        ),
        name=escape(person["legal_name"] if person else "No person selected"),
        report_href=f'/?p={person["id"]}' if person else "/",
        data=script_json(data),
        markers="".join(markers),
        rows="".join(rows),
        exposed=sum(counts["exposed"] for counts in data["current"].values()),
        gone=sum(counts["gone"] for counts in data["current"].values()),
    )


def spreadsheet_safe(value: Any) -> str:
    text = "" if value is None else str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def render_evidence_csv(con: sqlite3.Connection, person_id: int | None = None) -> str:
    fields = [
        "occurred_at_utc",
        "occurred_at_local",
        "actor",
        "person",
        "broker",
        "listing_url",
        "action",
        "channel",
        "request_id",
        "result",
        "evidence_path",
    ]
    sql = "SELECT " + ", ".join(fields) + " FROM v_evidence_chronology"
    args: tuple[Any, ...] = ()
    if person_id is not None:
        sql += " WHERE person_id = ?"
        args = (person_id,)
    sql += " ORDER BY occurred_at_utc ASC, action_log_id ASC"
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(fields)
    for row in con.execute(sql, args):
        writer.writerow([spreadsheet_safe(row[key]) for key in fields])
    return buf.getvalue()


def refresh_family_intake(con: sqlite3.Connection, person_id: int) -> None:
    row = con.execute("SELECT * FROM person WHERE id = ?", (person_id,)).fetchone()
    if not row:
        return
    person = dict(row)
    if person.get("relationship") == "self":
        return
    if person.get("deceased"):
        con.execute("UPDATE person SET intake_complete = 0 WHERE id = ?", (person_id,))
        return
    country = (person["residency_country"] or "US").upper()
    raw_reg = (person["residency_region"] or "").strip()
    reg_ok = True
    if country == "US" and raw_reg:
        reg_ok = _laws_module().normalize_region(raw_reg) in _laws_module().US_REGIONS
    has_email = bool(
        con.execute(
            "SELECT 1 FROM identifier WHERE person_id = ? AND kind = 'email' LIMIT 1",
            (person_id,),
        ).fetchone()
    )
    has_guardian_inbox = False
    if not has_email and person["consent_basis"] == "parent_of_minor":
        auth = con.execute(
            "SELECT inbox FROM filing_authority WHERE person_id = ? AND mode = 'guardian' "
            "AND revoked_at_utc IS NULL ORDER BY id DESC LIMIT 1",
            (person_id,),
        ).fetchone()
        if auth is not None:
            has_guardian_inbox = bool((auth[0] or "").strip()) or bool(
                con.execute(
                    "SELECT 1 FROM identifier i JOIN person p ON p.id = i.person_id "
                    "WHERE p.relationship = 'self' AND i.kind = 'email' LIMIT 1"
                ).fetchone()
            )
    complete = int(
        reg_ok
        and (has_email or has_guardian_inbox)
        and person["consent_basis"] in ("parent_of_minor", "authorized_agent")
    )
    con.execute(
        "UPDATE person SET intake_complete = ? WHERE id = ?",
        (complete, person_id),
    )


# Controls, format characters (zero-width, soft hyphen, BOM, bidi marks) and line/paragraph separators.
_REJECTED_CATEGORIES = frozenset(("Cc", "Cf", "Zl", "Zp"))
_BIDI_CONTROLS = frozenset("\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
# ZWNJ and ZWJ are Cf but are part of ordinary Persian, Kurdish and Indic spelling.
_ALLOWED_FORMAT = frozenset("\u200c\u200d")


def check_text(value: str, what: str, limit: int = 256) -> str:
    """Reject over-long values and control or bidi characters before they reach the db or agent-facing output."""
    if len(value) > limit:
        raise ValueError(f"{what} is longer than {limit} characters.")
    if any((unicodedata.category(ch) in _REJECTED_CATEGORIES and ch not in _ALLOWED_FORMAT)
           or ch in _BIDI_CONTROLS for ch in value):
        raise ValueError(f"{what} contains a control character.")
    return value


def clear_sample(con: sqlite3.Connection) -> None:
    """Real data entered by the CLI or the dashboard means this is no longer a synthetic demo database."""
    con.execute("DELETE FROM config WHERE key = 'sample'")


def add_identifier(con: sqlite3.Connection, person_id: int, kind: str, value: str) -> None:
    begin_write(con)
    kind = kind if kind in IDENT_KINDS else "other"
    value = check_text(value.strip(), "Identifier")
    if not value:
        raise ValueError("Identifier value required.")
    if not con.execute("SELECT 1 FROM person WHERE id = ?", (person_id,)).fetchone():
        raise ValueError(f"No such person {person_id}.")
    n = con.execute(
        "SELECT COUNT(*) FROM identifier WHERE person_id = ?",
        (person_id,),
    ).fetchone()[0]
    if n >= MAX_IDENTS:
        raise ValueError("Cap is 40 identifiers per person.")
    norm = normalize_ident(kind, value)
    if not norm:
        raise ValueError("Could not normalize that value.")
    if kind == "email":
        if not EMAIL_RE.fullmatch(norm):
            raise ValueError("That does not look like an email address.")
        # Store NFKC-folded value so fullwidth "@" or spaces never reach Reply-to lines.
        value = " ".join(unicodedata.normalize("NFKC", value).strip().split())
        key = email_dedupe_key(norm)
        taken = next(
            (r for r in con.execute("SELECT person_id, normalized FROM identifier WHERE kind = 'email'")
             if int(r[0]) != person_id and (r[1] == norm or email_dedupe_key(r[1]) == key)),
            None,
        )
        if taken:
            raise ValueError("That verify email is already on another roster person.")
    scan = 0 if kind in KEEP_KINDS else 1
    try:
        con.execute(
            """
            INSERT INTO identifier (person_id, kind, value, normalized, scan)
            VALUES (?, ?, ?, ?, ?)
            """,
            (person_id, kind, value, norm, scan),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("Already on this person.") from exc
    clear_sample(con)
    if kind == "email":
        rel_row = con.execute(
            "SELECT relationship FROM person WHERE id = ?", (person_id,)
        ).fetchone()
        if rel_row and rel_row["relationship"] == "self":
            for other in con.execute("SELECT id FROM person WHERE relationship != 'self'"):
                refresh_family_intake(con, int(other["id"]))
        else:
            refresh_family_intake(con, person_id)


def normalize_listing_url(value: str) -> str:
    """Canonical listing address: http(s) only, no credentials, lowercase scheme and host, no fragment."""
    text = check_text(unicodedata.normalize("NFKC", value).strip(), "Listing URL", LISTING_URL_MAX)
    if not text or any(ch.isspace() for ch in text):
        raise ValueError("Listing URL must be one web address with no spaces.")
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").rstrip(".")
    if scheme not in ("http", "https") or not host:
        raise ValueError("Listing URL must start with http:// or https://.")
    if parts.username is not None or parts.password is not None:
        raise ValueError("Listing URL must not contain a username or password.")
    netloc = f"[{host}]" if ":" in host else host
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("Listing URL has an invalid port.") from exc
    if port is not None:
        if port == 0:
            raise ValueError("Listing URL has an invalid port.")
        if not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
            netloc += f":{port}"
    return urlunsplit((scheme, netloc, parts.path, parts.query, ""))


def add_listing(
    con: sqlite3.Connection,
    person_id: int,
    broker: str,
    url: str,
    status: str = "found",
    found_via: str | None = None,
    pii_shown: str | None = None,
) -> int:
    """Record one listing the person confirmed is theirs. The status-history row comes from the schema trigger."""
    begin_write(con)
    if status not in LISTING_STATUSES:
        raise ValueError(f"Status must be one of: {', '.join(LISTING_STATUSES)}.")
    row = con.execute("SELECT * FROM person WHERE id = ?", (person_id,)).fetchone()
    if row is None:
        raise ValueError(f"No such person {person_id}.")
    person = dict(row)
    if person.get("deceased"):
        raise ValueError(DECEASED_GUIDANCE)
    if not person.get("active", 1) or not consent_ok(person.get("consent_basis")) or not person.get("intake_complete", 0):
        raise ValueError("Finish intake and confirm consent for this person before recording a listing.")
    name = clean_name(broker)
    if not name:
        raise ValueError("Broker name required.")
    norm = normalize_listing_url(url)
    via = check_text(" ".join((found_via or "").split()), "Found-via note") or None
    shown = check_text(" ".join((pii_shown or "").split()), "Shown-details note", 512) or None
    if con.execute("SELECT 1 FROM listing WHERE person_id = ? AND url = ?", (person_id, norm)).fetchone():
        raise ValueError("That listing is already recorded for this person.")
    row = con.execute(
        "SELECT id FROM broker WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1", (name,)
    ).fetchone()
    if row:
        broker_id = int(row[0])
    else:
        con.execute("INSERT INTO broker (name) VALUES (?)", (name,))
        broker_id = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
    now = utc_iso()
    try:
        con.execute(
            """
            INSERT INTO listing (
              person_id, broker_id, url, found_via, pii_shown, status, created_at_utc, updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (person_id, broker_id, norm, via, shown, status, now, now),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("That listing is already recorded for this person.") from exc
    listing_id = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
    clear_sample(con)
    return listing_id


def check_consent_fits(relationship: str, consent: str) -> None:
    """Parent-of-minor consent only makes sense for a child on the roster."""
    if consent == "parent_of_minor" and relationship != "child":
        raise ValueError(
            "parent_of_minor consent applies only to the relationship 'child'. "
            "Use authorized_agent for an adult."
        )


def add_family_member(con: sqlite3.Connection, fields: dict[str, str]) -> int:
    begin_write(con)
    n = con.execute("SELECT COUNT(*) FROM person").fetchone()[0]
    if n >= MAX_PEOPLE:
        raise ValueError("Household cap is 12 people.")
    name = check_text(fields.get("legal_name", "").strip(), "Name", 128)
    if not name:
        raise ValueError("Name required.")
    rel = fields.get("relationship", "other")
    if rel not in RELATIONSHIPS or rel == "self":
        rel = "other"
    consent = fields.get("consent_basis", "unconfirmed")
    if consent not in CONSENT or consent == "self":
        consent = "unconfirmed"
    deceased = 1 if str(fields.get("deceased", "")).strip().lower() in ("1", "true", "yes", "on") else 0
    if deceased and consent != "unconfirmed":
        raise ValueError(
            "Deceased relatives cannot use living-person consent (leave consent unconfirmed). "
            + DECEASED_GUIDANCE
        )
    check_consent_fits(rel, consent)
    primary = con.execute(
        "SELECT * FROM person WHERE relationship = 'self' ORDER BY id LIMIT 1"
    ).fetchone()
    raw_country = (fields.get("residency_country") or "").strip()
    raw_region = (fields.get("residency_region") or "").strip()
    raw_tz = (fields.get("timezone") or "").strip()
    if raw_country:
        country = raw_country.upper()
        if not (len(country) == 2 and country.isascii() and country.isalpha()):
            raise ValueError("Country must be a two-letter code such as US.")
    else:
        country = (primary["residency_country"] if primary else "US") or "US"
    if raw_region:
        clean_region = check_text(raw_region, "Region", 64)
        if country == "US":
            region: str | None = _laws_module().normalize_region(clean_region)
            if region not in _laws_module().US_REGIONS:
                raise ValueError(f"Region {region} is not a US state code or DC (for example GA).")
        else:
            region = clean_region.upper()
    elif raw_country:
        if country == "US":
            inherited = (
                _laws_module().normalize_region(primary["residency_region"])
                if primary and (primary["residency_country"] or "").upper() == "US"
                else ""
            )
            if inherited not in _laws_module().US_REGIONS:
                raise ValueError("A US person needs their state: pass --region with the state code or DC (for example GA).")
            region = inherited
        else:
            region = None
    else:
        region = primary["residency_region"] if primary else None
    if raw_tz:
        tz = normalize_timezone(raw_tz)
        if len(tz) > 64 or not valid_timezone(tz):
            raise ValueError(f"Unknown timezone {raw_tz!r}. Use an IANA name such as America/New_York.")
    else:
        tz = primary["timezone"] if primary else "UTC"
    cadence = primary["cadence_hours"] if primary else 168
    anon = primary["anonymity_mode"] if primary else "dedicated"
    if "deceased" in table_cols(con, "person"):
        con.execute(
            """
            INSERT INTO person (
              legal_name, residency_country, residency_region, timezone,
              cadence_hours, anonymity_mode, household_scope, relationship,
              consent_basis, active, drop_filed, intake_complete, deceased, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, 1, 0, 0, ?, ?)
            """,
            (name, country, region, tz, cadence, anon, rel, consent, deceased, utc_iso()),
        )
    else:
        con.execute(
            """
            INSERT INTO person (
              legal_name, residency_country, residency_region, timezone,
              cadence_hours, anonymity_mode, household_scope, relationship,
              consent_basis, active, drop_filed, intake_complete, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, 1, 0, 0, ?)
            """,
            (name, country, region, tz, cadence, anon, rel, consent, utc_iso()),
        )
    pid = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
    clear_sample(con)
    add_identifier(con, pid, "name", name)
    return pid


def row_id(raw: str | None) -> int:
    """Parse a posted row id; anything SQLite cannot bind is a plain bad request."""
    if raw == "":
        raise ValueError("Invalid id.")
    try:
        value = int((raw or "0").strip() or "0")
    except (TypeError, ValueError):
        raise ValueError("Invalid id.") from None  # never leak int()'s own error text
    if not 0 <= value <= 2**63 - 1:
        raise ValueError("That id is out of range.")
    return value


def add_primary_person(
    con: sqlite3.Connection, name: str, country: str = "US", region: str | None = None
) -> int:
    """Create the primary (self) roster person; there can be only one."""
    name = check_text((name or "").strip(), "Name", 128)
    name = " ".join(name.split())
    if not name:
        raise ValueError("Name required.")
    country = (country or "US").strip().upper()
    raw_reg = check_text((region or "").strip(), "Region", 64)
    if not (len(country) == 2 and country.isascii() and country.isalpha()):
        raise ValueError("Country must be a two-letter code such as US.")
    if country == "US":
        region = _laws_module().normalize_region(raw_reg) or None
        if not region:
            # No other command sets residency_region later, and nothing may be searched before it is known.
            raise ValueError("A US primary needs their state: pass --region with the state code or DC (for example GA).")
        if region not in _laws_module().US_REGIONS:
            raise ValueError(f"Region {region} is not a US state code or DC (for example GA).")
    else:
        region = raw_reg.upper() or None
    # Take the write lock before the checks, so two writers cannot both see "no primary yet".
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")
    existing = con.execute(
        "SELECT id FROM person WHERE relationship = 'self' ORDER BY id LIMIT 1"
    ).fetchone()
    if existing:
        raise ValueError(f"A primary person already exists (id {existing['id']}).")
    n = con.execute("SELECT COUNT(*) FROM person").fetchone()[0]
    if n >= MAX_PEOPLE:
        raise ValueError("Household cap is 12 people.")
    defaults = get_settings(con)
    con.execute(
        """
        INSERT INTO person (
          legal_name, residency_country, residency_region, timezone,
          cadence_hours, anonymity_mode, household_scope, relationship,
          consent_basis, active, drop_filed, intake_complete, created_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, 0, 'self', 'self', 1, 0, 0, ?)
        """,
        (name, country, region, defaults["timezone"], int(defaults["cadence_hours"]),
         defaults["anonymity_mode"], utc_iso()),
    )
    pid = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
    add_identifier(con, pid, "name", name)
    return pid


def complete_intake(con: sqlite3.Connection, person_id: int) -> None:
    """Mark the primary's intake finished (SKILL.md: only after intake questions)."""
    begin_write(con)
    row = con.execute(
        "SELECT relationship, residency_country, residency_region FROM person WHERE id = ?", (person_id,)
    ).fetchone()
    if not row:
        raise ValueError(f"No such person {person_id}.")
    if row["relationship"] != "self":
        raise ValueError(
            "Only the primary person is completed by hand; a family member completes "
            "automatically once they have confirmed consent and their own email "
            "(or record-filer --mode guardian for a minor)."
        )
    if (row["residency_country"] or "").upper() == "US":
        norm_reg = _laws_module().normalize_region(row["residency_region"])
        if norm_reg not in _laws_module().US_REGIONS:
            raise ValueError(
                "add the state first: pass --region on ryd.py add-primary (or run "
                "ryd.py update-person --person-id 1 --region GA). Nothing is searched until residency is known."
            )
    con.execute("UPDATE person SET intake_complete = 1 WHERE id = ?", (person_id,))


def apply_roster_post(con: sqlite3.Connection, fields: dict[str, str]) -> str:
    action = fields.get("action", "")
    if action == "add_ident":
        pid = row_id(fields.get("person_id"))
        add_identifier(con, pid, fields.get("kind", "alias"), fields.get("value", ""))
        return f"/roster?p={pid}"
    if action == "delete_ident":
        begin_write(con)
        iid = row_id(fields.get("ident_id"))
        row = con.execute(
            "SELECT i.person_id, i.kind, p.relationship FROM identifier i "
            "JOIN person p ON p.id = i.person_id WHERE i.id = ?",
            (iid,),
        ).fetchone()
        con.execute("DELETE FROM identifier WHERE id = ?", (iid,))
        if row:
            pid = int(row["person_id"])
            clear_sample(con)
            refresh_family_intake(con, pid)
            if row["kind"] == "email" and row["relationship"] == "self":
                for other in con.execute("SELECT id FROM person WHERE relationship != 'self'"):
                    refresh_family_intake(con, int(other["id"]))
        return f"/roster?p={row['person_id']}" if row else "/roster"
    if action == "toggle_scan":
        begin_write(con)
        iid = row_id(fields.get("ident_id"))
        row = con.execute(
            "SELECT person_id, kind FROM identifier WHERE id = ?", (iid,)
        ).fetchone()
        if row and row["kind"] in KEEP_KINDS:
            raise ValueError("Allowlist entries are never searched.")
        con.execute(
            "UPDATE identifier SET scan = CASE scan WHEN 1 THEN 0 ELSE 1 END WHERE id = ?",
            (iid,),
        )
        if row:
            clear_sample(con)
        return f"/roster?p={row['person_id']}" if row else "/roster"
    if action == "add_person":
        begin_write(con)
        con.execute("SAVEPOINT roster_add_person")
        try:
            pid = add_family_member(con, fields)
            email = (fields.get("email") or "").strip()
            if email:
                add_identifier(con, pid, "email", email)
        except Exception:
            con.execute("ROLLBACK TO roster_add_person")
            con.execute("RELEASE roster_add_person")
            raise
        con.execute("RELEASE roster_add_person")
        return f"/roster?p={pid}"
    if action == "set_consent":
        begin_write(con)
        pid = row_id(fields.get("person_id"))
        consent = fields.get("consent_basis", "unconfirmed")
        if consent not in CONSENT:
            consent = "unconfirmed"
        prow = con.execute("SELECT * FROM person WHERE id = ?", (pid,)).fetchone()
        if not prow:
            raise ValueError(f"No such person {pid}.")
        person = dict(prow)
        if person.get("deceased") and consent != "unconfirmed":
            raise ValueError(
                "Cannot set living-person consent on a deceased relative (clear the deceased flag first if recorded in error). "
                + DECEASED_GUIDANCE
            )
        if person["relationship"] == "self" and consent != "self":
            raise ValueError("Primary subject consent must remain 'self'.")
        if person["relationship"] != "self" and consent == "self":
            raise ValueError("Only the primary subject uses self-consent. Use authorized agent or parent of minor.")
        if person["relationship"] != "self":
            check_consent_fits(person["relationship"], consent)
        con.execute(
            "UPDATE person SET consent_basis = ? WHERE id = ?", (consent, pid)
        )
        if consent != "parent_of_minor":
            con.execute(
                "UPDATE filing_authority SET revoked_at_utc = ? "
                "WHERE person_id = ? AND mode = 'guardian' AND revoked_at_utc IS NULL",
                (utc_iso(), pid),
            )
        clear_sample(con)
        refresh_family_intake(con, pid)
        return f"/roster?p={pid}"
    if action == "set_deceased":
        pid = row_id(fields.get("person_id"))
        val = 1 if str(fields.get("deceased", "")).strip().lower() in ("1", "true", "yes", "on") else 0
        update_person(con, pid, deceased=val)
        return f"/roster?p={pid}"
    raise ValueError("Unknown roster action.")


def render_roster(report: dict[str, Any], flash: str = "") -> str:
    person = report["person"]
    pid = person["id"] if person else 0
    css = (Path(__file__).resolve().parent / "dashboard.css").read_text(
        encoding="utf-8"
    )
    who = people_nav(report.get("people") or [], pid or None, "roster")
    groups: dict[str, list[dict[str, Any]]] = {k: [] for k in IDENT_KINDS}
    for row in report.get("identifiers") or []:
        groups.setdefault(row["kind"], []).append(row)
    blocks = []
    for kind in IDENT_KINDS:
        rows = groups.get(kind) or []
        items = []
        for row in rows:
            is_keep = kind in KEEP_KINDS
            off = "" if (is_keep or row.get("scan", 1)) else " off"
            val_esc = escape(row["value"])
            if is_keep:
                scan_ctrl = '<span class="pill">allowlist · never searched</span>'
            else:
                scan_txt = "scanning" if row.get("scan", 1) else "paused"
                scan_ctrl = (
                    '<form method="post" action="/roster" class="inline">'
                    '<input type="hidden" name="action" value="toggle_scan">'
                    f'<input type="hidden" name="ident_id" value="{row["id"]}">'
                    f'<button type="submit" aria-label="{scan_txt}: {val_esc}">{scan_txt}</button>'
                    "</form>"
                )
            items.append(
                f'<li class="ident{off}">'
                f"<span>{val_esc}</span>"
                f"{scan_ctrl}"
                '<form method="post" action="/roster" class="inline">'
                '<input type="hidden" name="action" value="delete_ident">'
                f'<input type="hidden" name="ident_id" value="{row["id"]}">'
                f'<button type="submit" class="danger" aria-label="remove: {val_esc}">remove</button>'
                "</form>"
                "</li>"
            )
        empty = '<li class="muted">None</li>'
        blocks.append(
            f'<div class="ident-group"><h3>{escape(IDENT_LABELS.get(kind, kind.replace("_", " ")))}</h3>'
            f"<ul>{''.join(items) or empty}</ul></div>"
        )
    kind_opts = "".join(
        f'<option value="{k}">{escape(IDENT_LABELS.get(k, k.replace("_", " ")))}</option>'
        for k in IDENT_KINDS
        if k != "name"
    )
    rel_opts = "".join(
        f'<option value="{r}">{escape(RELATIONSHIP_LABELS.get(r, r.replace("_", " ")))}</option>'
        for r in RELATIONSHIPS
        if r != "self"
    )
    current_consent = person.get("consent_basis") if person else None
    is_primary = bool(person and person.get("relationship") == "self")
    consent_choices = [c for c in CONSENT if (c == "self") == is_primary]
    if current_consent and current_consent not in consent_choices:
        consent_choices.append(current_consent)
    consent_opts = "".join(
        f'<option value="{escape(c)}"{" selected" if current_consent == c else ""}>'
        f'{escape(CONSENT_LABELS.get(c, c.replace("_", " ")))}</option>'
        for c in consent_choices
    )
    if person:
        is_deceased = bool(person.get("deceased"))
        if is_deceased:
            consent_form = f"""<form method="post" action="/roster" class="panel form-row">
    <input type="hidden" name="action" value="set_deceased">
    <input type="hidden" name="person_id" value="{pid}">
    <input type="hidden" name="deceased" value="0">
    <span class="grow muted">Marked deceased (memorial / executor path only). Recorded in error?</span>
    <button type="submit">Clear deceased flag</button>
  </form>"""
        else:
            deceased_toggle = ""
            if not is_primary:
                deceased_toggle = f"""<form method="post" action="/roster" class="inline">
    <input type="hidden" name="action" value="set_deceased">
    <input type="hidden" name="person_id" value="{pid}">
    <input type="hidden" name="deceased" value="1">
    <button type="submit">Mark deceased (memorial path)</button>
  </form>"""
            consent_form = f"""<div class="panel form-row">
    <form method="post" action="/roster" class="inline form-row">
      <input type="hidden" name="action" value="set_consent">
      <input type="hidden" name="person_id" value="{pid}">
      <label>Consent
        <select name="consent_basis">{consent_opts}</select>
      </label>
      <button type="submit">Save</button>
    </form>
    {deceased_toggle}
  </div>"""
        ident_form = f"""<form method="post" action="/roster" class="panel form-row">
    <input type="hidden" name="action" value="add_ident">
    <input type="hidden" name="person_id" value="{pid}">
    <label>Kind <select name="kind">{kind_opts}</select></label>
    <label class="grow">Value <input name="value" required maxlength="200" placeholder="alias, street, phone, email, keep host"></label>
    <button type="submit">Add</button>
  </form>"""
        family_form = f"""<h2>Add family member</h2>
  <form method="post" action="/roster" class="panel form-row">
    <input type="hidden" name="action" value="add_person">
    <label class="grow">Legal name <input name="legal_name" required maxlength="120"></label>
    <label>Relationship <select name="relationship">{rel_opts}</select></label>
    <label>Consent
      <select name="consent_basis">
        <option value="unconfirmed" selected>{escape(CONSENT_LABELS["unconfirmed"])}</option>
        <option value="authorized_agent">{escape(CONSENT_LABELS["authorized_agent"])}</option>
        <option value="parent_of_minor">{escape(CONSENT_LABELS["parent_of_minor"])}</option>
      </select>
    </label>
    <label class="grow">Verify email (optional) <input name="email" type="email" maxlength="200" placeholder="their own email for verify links"></label>
    <label class="check"><input type="checkbox" name="deceased" value="1"> Deceased (memorial/executor path only)</label>
    <button type="submit">Add person</button>
  </form>"""
    else:
        consent_form = ident_form = ""
        family_form = (
            '<p class="callout"><strong>Add a primary person first</strong>'
            "<span>Tell your assistant your name, state, and email to get started, then reload this page.</span></p>"
        )
    flash_html = f'<p class="callout"><strong>{escape(flash)}</strong></p>' if flash else ""
    consent_note = ""
    if person and person.get("deceased"):
        consent_note = (
            '<p class="callout"><strong>Deceased relative (memorial / executor path).</strong>'
            "<span>Living-person opt-outs, CA DROP, and state privacy requests do not apply. "
            "Use each broker's own memorial or executor process instead (many accept an obituary "
            "link or a brief privacy-team email without full probate paperwork).</span></p>"
        )
    elif person and not consent_ok(person.get("consent_basis")):
        consent_note = (
            '<p class="callout"><strong>Not scanned.</strong>'
            "<span>Set consent: they authorized you, or you are the parent of a minor. "
            "Do not file as someone who did not agree.</span></p>"
        )
    elif person and not person.get("intake_complete", 0):
        if person.get("relationship") == "self":
            consent_note = (
                '<p class="callout"><strong>Not searched yet.</strong>'
                "<span>Finish intake with your assistant before searches or filings start.</span></p>"
            )
        else:
            consent_note = (
                '<p class="callout"><strong>Not searched yet.</strong>'
                "<span>Add this person's own email below (or record a guardian inbox for a minor) "
                "before searches or filings can run for them.</span></p>"
            )
    name = _as_text(person.get("legal_name")) if person else "Roster"
    report_href = f"/?p={pid}" if pid else "/"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{THEME_BOOT}
<title>Roster — {escape(name)}</title>
<style>{css}</style>
</head>
<body>
<div class="shell">
  <nav class="top" aria-label="Workspace">
    <div class="brand"><span class="mark"></span>remove-your-data</div>
    <div class="top-meta">
      <a href="{report_href}">report</a>
      {GEAR_LINK}
      {THEME_CTRL}
      <span class="chip">127.0.0.1</span>
    </div>
  </nav>
  {who}
  <p class="eyebrow">Household roster</p>
  <h1>{escape(name)}</h1>
  <p class="sub">Names, addresses, and phones here drive the search. Anything under "Leave this website up" or "Leave this page up" is protected and never removed. Each family member is a separate person with their own CA DROP request and verify email.</p>
  {flash_html}{consent_note}
  {consent_form}
  <h2>Scan identifiers</h2>
  <div class="ident-grid">{"".join(blocks)}</div>
  {ident_form}
  {family_form}
  <footer>One person per DROP. Distinct verify email per person. Loopback only.</footer>
</div>
</body>
</html>
"""


def render_settings(report: dict[str, Any], flash: str = "") -> str:
    settings = report.get("settings") or dict(SETTINGS_DEFAULTS)
    css = (Path(__file__).resolve().parent / "dashboard.css").read_text(
        encoding="utf-8"
    )
    hours = settings.get("cadence_hours", "168")
    cadence_opts = []
    for value, label in (
        ("24", "daily"),
        ("168", "weekly"),
        ("720", "every 30 days"),
        ("2160", "every 90 days"),
    ):
        sel = " selected" if hours == value else ""
        cadence_opts.append(f'<option value="{value}"{sel}>{label}</option>')
    if hours not in ("24", "168", "720", "2160"):
        cadence_opts.append(
            f'<option value="{escape(hours)}" selected>every {escape(hours)}h</option>'
        )
    anon = settings.get("anonymity_mode", "dedicated")
    anon_opts = "".join(
        f'<option value="{a}"{" selected" if anon == a else ""}>{a}</option>'
        for a in ("dedicated", "personal", "max")
    )
    refresh = settings.get("refresh_seconds", "30")
    refresh_opts = "".join(
        f'<option value="{v}"{" selected" if refresh == v else ""}>{lab}</option>'
        for v, lab in (
            ("0", "off"),
            ("15", "15s"),
            ("30", "30s"),
            ("60", "60s"),
            ("120", "2 min"),
        )
    )
    paused = is_paused(settings)
    flash_html = (
        f'<p class="callout"><strong>{escape(flash)}</strong></p>' if flash else ""
    )
    tz = escape(settings.get("timezone") or "UTC")
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{THEME_BOOT}
<title>Settings — remove-your-data</title>
<style>{css}</style>
</head>
<body>
<div class="shell">
  <nav class="top" aria-label="Workspace">
    <div class="brand"><span class="mark"></span>remove-your-data</div>
    <div class="top-meta">
      <a href="/">report</a>
      <a href="/roster">roster</a>
      {GEAR_LINK}
      {THEME_CTRL}
      <span class="chip">127.0.0.1</span>
    </div>
  </nav>
  <p class="eyebrow">Household</p>
  <h1>Settings</h1>
  <p class="sub">Routine for the agent loop. Same knobs: <span class="mono">ryd.py settings</span>. Do not scrape this page.</p>
  {flash_html}
  <form method="post" action="/settings" class="settings">
    <div class="panel">
      <p class="eyebrow">Scan routine</p>
      <div class="form-row">
        <label>Cadence
          <select name="cadence_hours">{"".join(cadence_opts)}</select>
        </label>
        <label>Pause scans
          <select name="paused">
            <option value="0"{" selected" if not paused else ""}>running</option>
            <option value="1"{" selected" if paused else ""}>paused</option>
          </select>
        </label>
      </div>
      <p class="muted">Weekly is the default. Legal clocks (DROP 45d, GDPR 30d) still fire sooner.</p>
    </div>
    <div class="panel">
      <p class="eyebrow">Defaults</p>
      <div class="form-row">
        <label>Anonymity
          <select name="anonymity_mode">{anon_opts}</select>
        </label>
        <label class="grow">Timezone
          <input name="timezone" value="{tz}" list="tzs" maxlength="64">
        </label>
      </div>
      <datalist id="tzs">
        <option value="UTC">
        <option value="America/Los_Angeles">
        <option value="America/Denver">
        <option value="America/Chicago">
        <option value="America/New_York">
        <option value="Europe/London">
        <option value="Europe/Paris">
        <option value="Australia/Sydney">
      </datalist>
    </div>
    <div class="panel">
      <p class="eyebrow">Dashboard</p>
      <div class="form-row">
        <label>Auto-refresh
          <select name="refresh_seconds">{refresh_opts}</select>
        </label>
      </div>
    </div>
    <div class="form-row">
      <label class="check">
        <input type="checkbox" name="apply_people" value="1">
        Apply cadence, anonymity, and timezone to everyone on the roster
      </label>
      <button type="submit">Save settings</button>
    </div>
  </form>
  <footer>Agents: ryd.py settings --show / --cadence 7d --paused 0</footer>
</div>
</body>
</html>
"""


def cmd_pack(args: argparse.Namespace) -> int:
    db = args.workspace / "takedown.db"
    with connect(db, readonly=True) as con:
        settings = get_settings(con)
        if is_paused(settings):
            print("# paused=1 — unpause with: ryd.py settings --paused 0", file=sys.stderr)
            return 0
        for key, _how in load_dead_urls():
            print(f"# dead-url skip {key}")
        people = list_people(con)
        primary = next(
            (p for p in people if p.get("relationship") == "self"), None
        )
        if primary is None or not primary.get("intake_complete", 0):
            print("# refusing search pack: primary intake is incomplete", file=sys.stderr)
            return 1
        targets = people
        if args.person_id:
            targets = [p for p in people if p["id"] == args.person_id]
            if not targets:
                print(f"# no person {args.person_id} in this workspace", file=sys.stderr)
        for person in targets:
            if not person.get("active", 1):
                continue
            if person.get("deceased"):
                print(
                    f"# skip {person['legal_name']} (deceased: use each broker's memorial/executor process, "
                    "not living-person opt-outs or CA DROP)",
                    file=sys.stderr,
                )
                continue
            if not consent_ok(person.get("consent_basis")):
                print(f"# skip {person['legal_name']} (unconfirmed consent)", file=sys.stderr)
                continue
            if not person.get("intake_complete", 0):
                print(f"# skip {person['legal_name']} (intake incomplete)", file=sys.stderr)
                continue
            print(f"# {person['id']} {person['legal_name']} ({person.get('relationship')})")
            idents = list_idents(con, person["id"])
            for row in idents:
                if row["kind"] in KEEP_KINDS:
                    print(f"# keep {row['kind']} {row['value']}")
            for q in scan_pack(idents):
                print(q)
    return 0


def cmd_settings(args: argparse.Namespace) -> int:
    db = args.workspace / "takedown.db"
    with connect(db, readonly=False) as con:
        current = get_settings(con)
        changing = args.apply_people or any(
            getattr(args, k) is not None
            for k in ("cadence", "anonymity", "timezone", "refresh", "paused")
        )
        if args.show and changing:
            print("--show only prints settings; drop it to change them.", file=sys.stderr)
            return 2
        if not changing:
            for key in SETTINGS_DEFAULTS:
                print(f"{key}={current[key]}")
            return 0
        fields = {
            "cadence_hours": args.cadence if args.cadence is not None else current["cadence_hours"],
            "anonymity_mode": args.anonymity if args.anonymity is not None else current["anonymity_mode"],
            "timezone": args.timezone if args.timezone is not None else current["timezone"],
            "refresh_seconds": str(args.refresh) if args.refresh is not None else current["refresh_seconds"],
            "paused": args.paused if args.paused is not None else current["paused"],
        }
        if args.apply_people:
            fields["apply_people"] = "1"
        try:
            apply_settings(con, fields)
            con.commit()
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        settings = get_settings(con)
        for key in SETTINGS_DEFAULTS:
            print(f"{key}={settings[key]}")
    return 0



def report_from_db(
    db: Path, person_id: int | None = None, *, fallback: bool = False
) -> dict[str, Any]:
    if not db.exists():
        raise FileNotFoundError(db)
    with connect(db, readonly=True) as con:
        return load_report(con, person_id, fallback=fallback)


def mkdir_private(path: Path) -> None:
    """mkdir -p; directories this call creates are 0700, existing ones are untouched.

    Walks the path one component at a time, the way the OS resolves it, and chmods only a
    directory its own os.mkdir made. Folding '..' first would be wrong both ways: for
    "P/newdir/.." the old parent walk chmodded P itself, and a lexical abspath disagrees
    with the OS when a component is a symlink.
    """
    cur = Path()
    for part in Path(path).parts:
        cur = cur / part
        if cur.exists():
            continue
        try:
            os.mkdir(cur, stat.S_IRWXU)
        except FileExistsError:
            continue
        os.chmod(cur, stat.S_IRWXU)  # mkdir's mode is masked by the umask
    path.mkdir(parents=True, exist_ok=True)  # raises if something on the way is not a directory


def write_private_bytes(path: Path, data: bytes) -> None:
    """Write a 0600 file, refusing to follow a symlink at ``path``."""
    mkdir_private(path.parent)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except OSError as exc:
        if exc.errno == errno.ELOOP or path.is_symlink():
            raise OSError(errno.ELOOP, f"refusing to write through a symlink: {path}") from None
        raise
    with os.fdopen(fd, "wb") as stream:
        if hasattr(os, "fchmod"):
            os.fchmod(stream.fileno(), stat.S_IRUSR | stat.S_IWUSR)
        else:
            os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        stream.write(data)


def write_private_text(path: Path, content: str) -> None:
    write_private_bytes(path, content.encode("utf-8"))


def check_out_path(out: Path, workspace: Path) -> None:
    """Refuse an --out that is a symlink, a directory, or would clobber the ledger (or its sidecars)."""
    if out.is_symlink():
        # Checked up front: write_private_bytes would refuse it anyway, but only after
        # law-request had already recorded the request.
        raise ValueError(f"--out is a symlink; refusing to write through it: {out}")
    if out.is_dir():
        raise ValueError(f"--out is a directory: {out}")
    db = workspace / "takedown.db"
    target = out.resolve()
    if target == REPO or REPO in target.parents:
        raise ValueError(f"--out must be outside this git clone: {out}")
    for suffix in ("", "-wal", "-shm", "-journal"):
        guarded = db.parent.resolve() / (db.name + suffix)
        same = target == guarded
        if not same and out.exists() and guarded.exists():
            same = os.path.samefile(out, guarded)
        if same:
            raise ValueError(f"--out would overwrite the ledger ({guarded.name}); pick another path: {out}")


def read_post(handler: BaseHTTPRequestHandler) -> dict[str, str]:
    content_type = (handler.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
    if content_type != "application/x-www-form-urlencoded":
        raise ValueError("Expected form-encoded POST")
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError as exc:
        raise ValueError("Invalid Content-Length") from exc
    if length < 0 or length > 64_000:
        raise ValueError("POST too large")
    raw = handler.rfile.read(length).decode("utf-8", "replace")
    return {k: (v[0] if v else "") for k, v in parse_qs(raw, keep_blank_values=True).items()}


def trusted_post_origin(handler: BaseHTTPRequestHandler) -> bool:
    """Reject browser POSTs initiated by a different web origin.

    The dashboard deliberately has no login because it is loopback-only. A hostile
    website can still submit a cross-origin HTML form to localhost, so browser POSTs
    must name the same origin as the request Host. Non-browser clients that omit both
    Origin and Referer remain supported for local automation.
    """
    fetch_site = (handler.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if fetch_site == "cross-site":
        return False
    origin = (handler.headers.get("Origin") or "").strip()
    if not origin:
        referer = (handler.headers.get("Referer") or "").strip()
        if referer:
            try:
                parsed_referer = urlparse(referer)
            except ValueError:
                return False  # malformed bracketed host (http://[::1): fail closed
            if not (parsed_referer.scheme and parsed_referer.netloc):
                return False  # present but unusable (evil.com/x, //evil.com/x, file:///x): fail closed
            origin = f"{parsed_referer.scheme}://{parsed_referer.netloc}"
    if not origin:
        return True
    try:
        parsed = urlparse(origin)
        host_name = parsed.hostname
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not host_name:
        return False
    request_host = (handler.headers.get("Host") or "").strip().lower()
    return bool(request_host and parsed.netloc.lower() == request_host)


LOCAL_HOST_RE = re.compile(r"^(localhost|127\.0\.0\.1|\[::1\])(:[0-9]{1,5})?$", re.I)


def trusted_request_host(handler: BaseHTTPRequestHandler) -> bool:
    if getattr(handler, "allow_remote_preview", False):
        return True
    raw = (handler.headers.get("Host") or "").strip()
    return bool(LOCAL_HOST_RE.match(raw))


def person_query(qs: dict[str, list[str]]) -> int | None:
    raw = (qs.get("p") or [None])[0]
    try:
        n = int(raw) if raw else None
    except (TypeError, ValueError):
        return None
    return n if n is not None and 0 < n < 2**63 else None


FLASH_OK = ("Saved.", "Marked sent.")


def flash_text(qs: dict[str, list[str]]) -> str:
    """Flash from the query string, limited so a crafted link cannot show a fake banner.

    `ok` is shown only when it is a message this server redirects with.
    `err` is free text (the ValueError message), so it is capped and prefixed
    with "Error: " and can never read as a success banner.
    """
    err = (qs.get("err") or [""])[0]
    if err:
        one_line = " ".join(err.split())[:160]
        return f"Error: {one_line}"
    ok = (qs.get("ok") or [""])[0]
    return ok if ok in FLASH_OK else ""


class Handler(BaseHTTPRequestHandler):
    db_path: Path
    allow_remote_preview = False
    server_version = "ryd-dashboard/0.1"
    timeout = 15  # socket timeout: a client that stalls mid-request cannot hold a thread forever

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - matches the base-class signature
        line = "%s - %s" % (self.address_string(), format % args)
        sys.stderr.write(re.sub(r"[\x00-\x1f\x7f-\x9f]", "?", line) + "\n")

    def _send(self, code: int, body: bytes, content_type: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'; img-src 'self' data:; "
            "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def _database_error(self, exc: sqlite3.Error) -> None:
        # Log the class only: the message can carry a path or SQL text.
        sys.stderr.write("dashboard database error: %s\n" % type(exc).__name__)
        self._send(500, b"database error\n", "text/plain; charset=utf-8")

    def _redirect(self, location: str) -> None:
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        if not trusted_request_host(self):
            self._send(403, b"untrusted Host header\n", "text/plain; charset=utf-8")
            return
        try:
            parsed = urlparse(self.path)
        except ValueError:
            self._send(400, b"bad request\n", "text/plain; charset=utf-8")
            return
        path = parsed.path
        qs = parse_qs(parsed.query)
        hero = (qs.get("hero") or ["0"])[0] in ("1", "true", "yes")
        pid = person_query(qs)
        if path == "/health":
            self._send(200, b"ok\n", "text/plain; charset=utf-8")
            return
        if path not in ("/", "/index.html", "/report.html", "/landscape", "/roster", "/settings", "/export.csv"):
            self._send(404, b"not found\n", "text/plain; charset=utf-8")
            return
        try:
            report = report_from_db(self.db_path, pid, fallback=path != "/landscape")
        except FileNotFoundError:
            self._send(404, b"database not found\n", "text/plain; charset=utf-8")
            return
        except sqlite3.Error as exc:
            self._database_error(exc)
            return
        if self.allow_remote_preview and self.client_address[0] not in ("127.0.0.1", "::1") and not report.get("sample"):
            self._send(403, b"database is not synthetic demo data\n", "text/plain; charset=utf-8")
            return
        if path in ("/", "/index.html"):
            flash = flash_text(qs)
            html = render_html(
                report,
                live=True,
                hero=hero,
                flash=flash,
                remote_preview=self.allow_remote_preview,
            )
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/report.html":
            html = render_html(report, live=False, hero=hero)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/landscape":
            html = render_landscape(report)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/roster":
            flash = flash_text(qs)
            html = render_roster(report, flash=flash)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/settings":
            flash = flash_text(qs)
            html = render_settings(report, flash=flash)
            self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/export.csv":
            try:
                with connect(self.db_path, readonly=True) as con:
                    body = render_evidence_csv(con, pid)
            except sqlite3.Error as exc:
                self._database_error(exc)
                return
            self._send(
                200,
                body.encode("utf-8"),
                "text/csv; charset=utf-8",
            )
        else:
            self._send(404, b"not found\n", "text/plain; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        if not trusted_request_host(self):
            self._send(403, b"untrusted Host header\n", "text/plain; charset=utf-8")
            return
        if not self.allow_remote_preview and self.client_address[0] not in ("127.0.0.1", "::1"):
            self._send(403, b"loopback only\n", "text/plain; charset=utf-8")
            return
        if not trusted_post_origin(self):
            self._send(403, b"cross-origin POST refused\n", "text/plain; charset=utf-8")
            return
        try:
            parsed = urlparse(self.path)
        except ValueError:
            self._send(400, b"bad request\n", "text/plain; charset=utf-8")
            return
        path = parsed.path
        if path not in ("/settings", "/roster", "/mark-sent"):
            self._send(404, b"not found\n", "text/plain; charset=utf-8")
            return
        if self.allow_remote_preview and path in ("/roster", "/mark-sent"):
            msg = (
                b"remote preview cannot mark drafts sent\n"
                if path == "/mark-sent"
                else b"remote preview cannot edit roster\n"
            )
            self._send(403, msg, "text/plain; charset=utf-8")
            return
        try:
            fields = read_post(self)
        except ValueError as exc:
            dest = "/settings" if path == "/settings" else ("/" if path == "/mark-sent" else "/roster")
            self._redirect(dest + "?err=" + quote(str(exc)))
            return
        if path == "/mark-sent":
            pid_raw = (fields.get("person_id") or "").strip()
            try:
                pid_val = int(pid_raw) if pid_raw else None
                if pid_val is not None and not (0 < pid_val < 2**63):
                    pid_val = None
            except ValueError:
                pid_val = None
            base_dest = f"/?p={pid_val}" if pid_val else "/"
            sep = "&" if "?" in base_dest else "?"
            try:
                case_id = row_id(fields.get("case_id"))
                step = (fields.get("step") or "").strip() or None
                with connect(self.db_path, readonly=False) as con:
                    rr = _reply_module()
                    p_row = con.execute(
                        "SELECT p.id, p.timezone FROM broker_case c "
                        "JOIN person p ON p.id = c.person_id WHERE c.id = ?",
                        (case_id,),
                    ).fetchone()
                    today = rr.person_today(p_row["timezone"]) if p_row else rr.default_today()
                    rr.mark_sent(con, case_id=case_id, today=today, step=step)
                    clear_sample(con)
                    con.commit()
                    if p_row:
                        base_dest = f"/?p={int(p_row['id'])}"
                        sep = "&"
            except ValueError as exc:
                self._redirect(f"{base_dest}{sep}err=" + quote(str(exc)))
                return
            except (sqlite3.Error, FileNotFoundError) as exc:
                sys.stderr.write("dashboard database error: %s\n" % type(exc).__name__)
                self._redirect(f"{base_dest}{sep}err=" + quote("Database error."))
                return
            self._redirect(f"{base_dest}{sep}ok=" + quote("Marked sent."))
            return
        if path == "/settings":
            try:
                with connect(self.db_path, readonly=False) as con:
                    apply_settings(con, fields)
                    con.commit()
            except ValueError as exc:
                self._redirect("/settings?err=" + quote(str(exc)))
                return
            except (sqlite3.Error, FileNotFoundError) as exc:
                sys.stderr.write("dashboard database error: %s\n" % type(exc).__name__)
                self._redirect("/settings?err=" + quote("Database error."))
                return
            self._redirect("/settings?ok=" + quote("Saved."))
            return
        if path != "/roster":
            self._send(404, b"not found\n", "text/plain; charset=utf-8")
            return
        roster_pid: int | None = None
        raw_rpid = (fields.get("person_id") or "").strip()
        if raw_rpid:
            try:
                parsed_rpid = int(raw_rpid)
                if 0 < parsed_rpid < 2**63:
                    roster_pid = parsed_rpid
            except ValueError:
                roster_pid = None
        err_tail = f"&p={roster_pid}" if roster_pid else ""
        try:
            with connect(self.db_path, readonly=False) as con:
                dest = apply_roster_post(con, fields)
                con.commit()
        except ValueError as exc:
            self._redirect("/roster?err=" + quote(str(exc)) + err_tail)
            return
        except (sqlite3.Error, FileNotFoundError) as exc:
            sys.stderr.write("dashboard database error: %s\n" % type(exc).__name__)
            self._redirect("/roster?err=" + quote("Database error.") + err_tail)
            return
        self._redirect(dest)


def preview_mode() -> bool:
    return os.environ.get("RYD_PREVIEW", "").strip().lower() in ("1", "true", "yes")


class ThreadingHTTPServerV6(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def serve(db: Path, host: str, port: int, *, allow_preview: bool = False) -> None:
    loopback = host in ("127.0.0.1", "localhost", "::1")
    remote_preview = allow_preview and preview_mode() and not loopback
    if not loopback and not remote_preview:
        print(
            "Refusing to bind a PII dashboard off loopback. Use 127.0.0.1.",
            file=sys.stderr,
        )
        sys.exit(2)
    if remote_preview:
        with connect(db, readonly=True) as con:
            sample = con.execute(
                "SELECT value FROM config WHERE key = 'sample'"
            ).fetchone()
        if not sample or sample[0] in ("", "0"):
            print(
                "Refusing off-loopback preview: database is not synthetic demo data.",
                file=sys.stderr,
            )
            sys.exit(2)
    if not loopback:
        print(
            "RYD_PREVIEW=1: exposing synthetic --demo data off loopback.",
            file=sys.stderr,
        )
    with connect(db, readonly=False) as con:
        migrate(con)
    Handler.db_path = db
    Handler.allow_remote_preview = remote_preview
    server_cls = ThreadingHTTPServerV6 if ":" in host else ThreadingHTTPServer
    try:
        httpd = server_cls((host, port), Handler)
    except (OSError, OverflowError) as exc:
        print(f"Cannot listen on {host}:{port}: {exc}", file=sys.stderr)
        sys.exit(2)
    port = httpd.server_address[1]  # --port 0 lets the OS pick; show the port it picked
    shown = f"[{host}]" if ":" in host else host
    print(f"Dashboard http://{shown}:{port}/  (db {db})", file=sys.stderr)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("stopped", file=sys.stderr)
    finally:
        httpd.server_close()


def cmd_init(args: argparse.Namespace) -> int:
    try:
        db = init_workspace(args.workspace)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(db)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    if args.demo:
        workspace = Path(args.workspace) if args.workspace else Path(tempfile.mkdtemp(prefix="ryd-demo-"))
        print(f"# demo workspace: {workspace}", file=sys.stderr)
        try:
            db = init_workspace(workspace)
        except (ValueError, OSError) as exc:
            print(exc, file=sys.stderr)
            return 1
        with connect(db, readonly=False) as con:
            if con.execute("SELECT COUNT(*) FROM person").fetchone()[0] == 0:
                seed_demo(con)
        serve(db, args.host, args.port, allow_preview=True)
        return 0
    if not args.workspace:
        print("--workspace is required unless --demo", file=sys.stderr)
        return 2
    db = args.workspace / "takedown.db"
    if not db.exists():
        print(f"missing {db} — run: ryd.py init --workspace {args.workspace}", file=sys.stderr)
        return 1
    serve(db, args.host, args.port)
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    db = args.workspace / "takedown.db"
    report = report_from_db(db)
    out = args.out or (args.workspace / "exports" / "report.html")
    try:
        check_out_path(out, args.workspace)
        write_private_text(out, render_html(report, live=False))
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(out)
    return 0


def cmd_export_csv(args: argparse.Namespace) -> int:
    db = args.workspace / "takedown.db"
    out = args.out or (args.workspace / "exports" / "evidence-log.csv")
    with connect(db, readonly=True) as con:
        content = render_evidence_csv(con)
    try:
        check_out_path(out, args.workspace)
        write_private_text(out, content)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(out)
    return 0


def update_person(
    con: sqlite3.Connection,
    person_id: int,
    *,
    name: str | None = None,
    country: str | None = None,
    region: str | None = None,
    timezone_name: str | None = None,
    consent: str | None = None,
    active: int | None = None,
    drop_filed: int | None = None,
    deceased: int | None = None,
) -> None:
    """Update a single roster person without clobbering other household members."""
    begin_write(con)
    row = con.execute("SELECT * FROM person WHERE id = ?", (person_id,)).fetchone()
    if row is None:
        raise ValueError(f"No such person {person_id}.")
    person = dict(row)
    updates: dict[str, Any] = {}
    if deceased is not None:
        dec_val = 1 if deceased else 0
        if dec_val == 1 and person["relationship"] == "self":
            raise ValueError("Cannot mark the primary subject deceased.")
        updates["deceased"] = dec_val
    effective_deceased = bool(updates["deceased"]) if "deceased" in updates else bool(person.get("deceased", 0))
    if name is not None:
        clean_nm = check_text(name.strip(), "Name", 128)
        clean_nm = " ".join(clean_nm.split())
        if not clean_nm:
            raise ValueError("Name required.")
        updates["legal_name"] = clean_nm
    new_country = person["residency_country"]
    if country is not None:
        c = country.strip().upper()
        if not (len(c) == 2 and c.isascii() and c.isalpha()):
            raise ValueError("Country must be a two-letter code such as US.")
        new_country = c
        updates["residency_country"] = c
    if region is not None:
        clean_r = check_text(region.strip(), "Region", 64)
        if new_country == "US":
            r: str | None = _laws_module().normalize_region(clean_r) or None
            if not r or r not in _laws_module().US_REGIONS:
                raise ValueError(f"Region {r or '(none)'} is not a US state code or DC (for example GA).")
        else:
            r = clean_r.upper() or None
        updates["residency_region"] = r
    elif country is not None and new_country != person["residency_country"]:
        if new_country == "US":
            raise ValueError("A US person needs their state: pass --region with the state code or DC (for example GA).")
        updates["residency_region"] = None
    elif country is not None and new_country == "US":
        existing_r = _laws_module().normalize_region(person.get("residency_region"))
        if existing_r not in _laws_module().US_REGIONS:
            raise ValueError("A US person needs their state: pass --region with the state code or DC (for example GA).")
    if timezone_name is not None:
        tz = normalize_timezone(timezone_name)
        if len(tz) > 64 or not valid_timezone(tz):
            raise ValueError(f"Unknown timezone {timezone_name!r}. Use an IANA name such as America/New_York.")
        updates["timezone"] = tz
    if consent is not None:
        if consent not in CONSENT:
            raise ValueError(f"Consent must be one of: {', '.join(CONSENT)}.")
        if effective_deceased and consent != "unconfirmed":
            raise ValueError(
                "Deceased relatives cannot use living-person consent (clear --deceased 0 first if recorded in error). "
                + DECEASED_GUIDANCE
            )
        if person["relationship"] == "self" and consent != "self":
            raise ValueError("Primary subject must use self consent.")
        if person["relationship"] != "self":
            if consent == "self":
                raise ValueError("Only the primary subject uses self-consent. Use authorized_agent or parent_of_minor.")
            check_consent_fits(person["relationship"], consent)
        updates["consent_basis"] = consent
    if active is not None:
        updates["active"] = 1 if active else 0
    if drop_filed is not None:
        if effective_deceased and drop_filed:
            raise ValueError("CA DROP applies only to living residents, not deceased relatives. " + DECEASED_GUIDANCE)
        updates["drop_filed"] = 1 if drop_filed else 0
    if updates.get("deceased") == 1:
        updates["consent_basis"] = "unconfirmed"
        updates["intake_complete"] = 0
        updates["drop_filed"] = 0
    if not updates:
        raise ValueError("Nothing to update; pass at least one field flag.")
    cols = ", ".join(f"{k} = ?" for k in updates)
    con.execute(f"UPDATE person SET {cols} WHERE id = ?", (*updates.values(), person_id))
    clear_sample(con)
    if "legal_name" in updates:
        norm_nm = normalize_ident("name", updates["legal_name"])
        if norm_nm and not con.execute(
            "SELECT 1 FROM identifier WHERE person_id = ? AND kind = 'name' AND normalized = ?",
            (person_id, norm_nm),
        ).fetchone():
            n_idents = con.execute(
                "SELECT COUNT(*) FROM identifier WHERE person_id = ?", (person_id,)
            ).fetchone()[0]
            if n_idents < MAX_IDENTS:
                con.execute(
                    "INSERT INTO identifier (person_id, kind, value, normalized, scan) VALUES (?, 'name', ?, ?, 1)",
                    (person_id, updates["legal_name"], norm_nm),
                )
    if "consent_basis" in updates:
        if updates["consent_basis"] != "parent_of_minor":
            con.execute(
                "UPDATE filing_authority SET revoked_at_utc = ? "
                "WHERE person_id = ? AND mode = 'guardian' AND revoked_at_utc IS NULL",
                (utc_iso(), person_id),
            )
        refresh_family_intake(con, person_id)
    residency_changed = (
        ("residency_country" in updates and updates["residency_country"] != person["residency_country"])
        or ("residency_region" in updates and (updates["residency_region"] or "") != (person.get("residency_region") or ""))
    )
    if residency_changed:
        con.execute(
            "UPDATE residency_attestation SET revoked_at_utc = ? "
            "WHERE person_id = ? AND revoked_at_utc IS NULL",
            (utc_iso(), person_id),
        )
        refresh_family_intake(con, person_id)
    if "deceased" in updates:
        if updates["deceased"] == 1:
            now_iso = utc_iso()
            if table_cols(con, "residency_attestation"):
                con.execute(
                    "UPDATE residency_attestation SET revoked_at_utc = ? "
                    "WHERE person_id = ? AND revoked_at_utc IS NULL",
                    (now_iso, person_id),
                )
            if table_cols(con, "filing_authority"):
                con.execute(
                    "UPDATE filing_authority SET revoked_at_utc = ? "
                    "WHERE person_id = ? AND revoked_at_utc IS NULL",
                    (now_iso, person_id),
                )
        refresh_family_intake(con, person_id)


def cmd_add_person(args: argparse.Namespace) -> int:
    db = args.workspace / "takedown.db"
    if not db.exists():
        print("missing workspace — run init first", file=sys.stderr)
        return 1
    try:
        with connect(db, readonly=False) as con:
            pid = add_family_member(
                con,
                {
                    "legal_name": args.name,
                    "relationship": args.relationship,
                    "consent_basis": args.consent,
                    "residency_country": args.country or "",
                    "residency_region": args.region or "",
                    "timezone": args.timezone or "",
                    "deceased": "1" if getattr(args, "deceased", False) else "0",
                },
            )
            clear_sample(con)
            con.commit()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(pid)
    return 0


def cmd_update_person(args: argparse.Namespace) -> int:
    db = args.workspace / "takedown.db"
    try:
        with connect(db, readonly=False) as con:
            update_person(
                con,
                args.person_id,
                name=args.name,
                country=args.country,
                region=args.region,
                timezone_name=args.timezone,
                consent=args.consent,
                active=int(args.active) if args.active is not None else None,
                drop_filed=int(args.drop_filed) if args.drop_filed is not None else None,
                deceased=int(args.deceased) if getattr(args, "deceased", None) is not None else None,
            )
            con.commit()
    except (ValueError, sqlite3.Error) as exc:
        print(exc, file=sys.stderr)
        return 1
    print("ok")
    return 0


def cmd_add_primary(args: argparse.Namespace) -> int:
    db = args.workspace / "takedown.db"
    try:
        with connect(db, readonly=False) as con:
            pid = add_primary_person(con, args.name, args.country, args.region)
            con.commit()
    except (ValueError, sqlite3.Error) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(pid)
    return 0


def cmd_intake_complete(args: argparse.Namespace) -> int:
    db = args.workspace / "takedown.db"
    try:
        with connect(db, readonly=False) as con:
            complete_intake(con, args.person_id)
            con.commit()
    except (ValueError, sqlite3.Error) as exc:
        print(exc, file=sys.stderr)
        return 1
    print("ok")
    return 0


def cmd_add_ident(args: argparse.Namespace) -> int:
    db = args.workspace / "takedown.db"
    try:
        with connect(db, readonly=False) as con:
            add_identifier(con, args.person_id, args.kind, args.value)
            clear_sample(con)
            con.commit()
    except (ValueError, sqlite3.Error) as exc:
        print(exc, file=sys.stderr)
        return 1
    print("ok")
    return 0


def cmd_add_listing(args: argparse.Namespace) -> int:
    db = args.workspace / "takedown.db"
    try:
        with connect(db, readonly=False) as con:
            listing_id = add_listing(
                con, args.person_id, args.broker, args.url,
                args.status, args.found_via, args.pii_shown,
            )
            con.commit()
    except (ValueError, sqlite3.Error) as exc:
        print(exc, file=sys.stderr)
        return 1
    # The address stays in the private workspace; only the id is echoed.
    print(listing_id)
    return 0



def _report_module():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import ryd_report  # noqa: PLC0415
    return ryd_report


def _load_for_cli(args: argparse.Namespace) -> dict[str, Any] | None:
    db = args.workspace / "takedown.db"
    if not db.exists():
        print(f"missing {db} - run: ryd.py init --workspace {args.workspace}", file=sys.stderr)
        return None
    report = report_from_db(db, args.person_id)
    if args.person_id is not None and report["person"] is None:
        # An empty "0 listings" report for the wrong id reads as "nothing outstanding".
        print(f"no person {args.person_id} in this workspace", file=sys.stderr)
        return None
    return report


def cmd_recap(args: argparse.Namespace) -> int:
    """Read-only session-start summary for an agent that has lost context."""
    rr = _report_module()
    report = _load_for_cli(args)
    if report is None:
        return 1
    model = rr.card_model(report, names=args.names)
    sys.stdout.write(rr.render_json(model) if args.json else rr.render_recap(report, model))
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """Chat-ready results: --md (default) | --text | --json | --image."""
    rr = _report_module()
    report = _load_for_cli(args)
    if report is None:
        return 1
    model = rr.card_model(report, names=args.names)
    if args.image:
        try:
            png, backend = rr.render_png(model, theme=args.theme, backend=args.backend)
        except rr.BackendUnavailable as exc:
            print(exc, file=sys.stderr)
            return 1
        default_png = f"report-card-p{args.person_id}.png" if args.person_id is not None else "report-card.png"
        out = args.out or (args.workspace / "exports" / default_png)
        try:
            check_out_path(out, args.workspace)
            write_private_bytes(out, png)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        except OSError as exc:
            print(f"cannot write {out}: {exc}", file=sys.stderr)
            return 1
        print(out)
        print(f"# renderer={backend}; attach this PNG in chat. If the host cannot show images, "
              f"send: ryd.py report --md", file=sys.stderr)
        return 0
    if args.json:
        text = rr.render_json(model)
    elif args.text:
        text = rr.render_text(model)
    else:
        text = rr.render_md(model, emoji=not args.no_emoji)
    if args.out:
        try:
            check_out_path(args.out, args.workspace)
            write_private_text(args.out, text)
        except (ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(args.out)
        return 0
    sys.stdout.write(text)
    return 0


# ---------------------------------------------------------------- US state law packs


def _laws_module():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import ryd_laws  # noqa: PLC0415
    return ryd_laws


def local_today() -> date:
    return datetime.now().date()


def law_person(con: sqlite3.Connection, person_id: int, *, filing: bool) -> dict[str, Any]:
    row = con.execute("SELECT * FROM person WHERE id = ?", (person_id,)).fetchone()
    if row is None:
        raise ValueError(f"no person {person_id}")
    person = dict(row)
    if person.get("deceased"):
        raise ValueError(DECEASED_GUIDANCE)
    if filing:
        if not person.get("active", 1):
            raise ValueError("person is inactive")
        if not consent_ok(person.get("consent_basis")):
            raise ValueError("consent is unconfirmed; confirm it on the roster first")
        if not person.get("intake_complete", 0):
            raise ValueError("intake is incomplete; finish intake first")
    return person


def record_attestation(con: sqlite3.Connection, person_id: int, region: str,
                       attested_on: str | None = None) -> int:
    begin_write(con)
    laws = _laws_module()
    region = laws.normalize_region(region)
    if region not in laws.US_REGIONS:
        raise ValueError(f"{region or '(none)'} is not a US state or DC")
    person = law_person(con, person_id, filing=False)
    if (person.get("residency_country") or "US").upper() != "US":
        raise ValueError(
            "US state residency attestation requires residency_country=US "
            "(run ryd.py update-person --person-id N --country US --region XX first)"
        )
    basis = person.get("consent_basis")
    if not person.get("active", 1) or not consent_ok(basis):
        raise ValueError("attestation needs an active person with confirmed consent")
    parsed_on = laws.parse_date(attested_on if attested_on is not None else local_today().isoformat())
    _reply_module().check_not_future(parsed_on, "attestation date", local_today())
    on = parsed_on.isoformat()
    who = {"self": "The person", "parent_of_minor": "The parent or guardian",
           "authorized_agent": "The household helper or authorized agent, on the person's word,"}[basis]
    statement = f"{who} stated the person is a resident of {laws.US_REGIONS[region]}."
    now = utc_iso()
    con.execute(
        "UPDATE residency_attestation SET revoked_at_utc = ? "
        "WHERE person_id = ? AND revoked_at_utc IS NULL",
        (now, person_id),
    )
    con.execute(
        "INSERT INTO residency_attestation (person_id, country, region, attested_by, statement,"
        " attested_on, created_at_utc) VALUES (?, 'US', ?, ?, ?, ?, ?)",
        (person_id, region, basis, statement, on, now),
    )
    return int(con.execute("SELECT last_insert_rowid()").fetchone()[0])


def current_attestation(con: sqlite3.Connection, person_id: int) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT * FROM residency_attestation WHERE person_id = ? AND revoked_at_utc IS NULL "
        "ORDER BY id DESC LIMIT 1",
        (person_id,),
    ).fetchone()
    return dict(row) if row else None


HOUSEHOLD_TIP = (
    "Recommended for family: file as the person, in their own name, from their own inbox "
    "(household inbox, the default) so verify/OTP links land there."
)
FAMILY = ("spouse", "partner", "child", "parent")
# record-filer columns that old workspaces require; inferred, never asked for.
FILER_RELATIONSHIP = {"self": "self", "spouse": "spouse_partner", "partner": "spouse_partner",
                      "child": "adult_family_member", "parent": "adult_family_member"}


def person_inbox(con: sqlite3.Connection, person_id: int) -> str | None:
    row = con.execute(
        "SELECT value FROM identifier WHERE person_id = ? AND kind = 'email' ORDER BY id LIMIT 1",
        (person_id,),
    ).fetchone()
    return row[0] if row else None


def default_filing_mode(person: dict[str, Any]) -> str | None:
    """Mode used when no record-filer note exists. Family files as the person (household inbox)."""
    roster = person.get("consent_basis")
    rel = person.get("relationship") or "self"
    if not consent_ok(roster):
        return None
    if roster == "self" or rel == "self":
        return "self"
    if roster == "authorized_agent" and rel not in FAMILY:
        return "authorized_agent"
    return "household_inbox"


def record_filer(
    con: sqlite3.Connection,
    person_id: int,
    *,
    mode: str,
    filer: str | None = None,
    inbox: str | None = None,
    note: str | None = None,
) -> int:
    """Optional note of who files for a person and how; replaces the previous note.

    Nothing requires it: without one, family members file in household-inbox mode.
    """
    begin_write(con)
    laws = _laws_module()
    person = law_person(con, person_id, filing=False)
    if not consent_ok(person.get("consent_basis")):  # junk or NULL consent fails closed, like every other gate
        raise ValueError("consent is unconfirmed; confirm it on the roster first")
    rel = person.get("relationship") or "self"
    is_self = person.get("consent_basis") == "self" or rel == "self"
    errs = laws.check_filing(mode=mode, self_filer=is_self)
    if errs:
        raise ValueError("; ".join(errs))
    if person.get("consent_basis") == "unconfirmed":
        raise ValueError("consent is unconfirmed; confirm it on the roster first")
    if mode == "guardian" and person.get("consent_basis") != "parent_of_minor":
        raise ValueError("guardian mode needs parent_of_minor consent on the roster "
                         "(the letter says the sender is the parent or legal guardian of a minor)")
    if person.get("consent_basis") == "parent_of_minor":
        relationship, basis = "parent_of_minor", "parent_or_guardian_of_minor"
    elif is_self:
        relationship, basis = "self", "self"
    else:
        relationship, basis = FILER_RELATIONSHIP.get(rel, "other_adult"), "subject_consent"
    clean_inbox: str | None = None
    if inbox is not None and inbox.strip():
        raw_inbox = check_text(inbox.strip(), "Inbox")
        norm_inbox = normalize_ident("email", raw_inbox)
        if not norm_inbox or not EMAIL_RE.fullmatch(norm_inbox):
            raise ValueError("Inbox must be a valid email address.")
        clean_inbox = " ".join(unicodedata.normalize("NFKC", raw_inbox).strip().split())
    clean_filer = check_text((filer or "").strip(), "Filer", 128) if (filer or "").strip() else ("self" if is_self else "household")
    clean_note = check_text((note or "").strip(), "Note", 512) if (note or "").strip() else None
    now = utc_iso()
    con.execute(
        "UPDATE filing_authority SET revoked_at_utc = ? WHERE person_id = ? AND revoked_at_utc IS NULL",
        (now, person_id),
    )
    con.execute(
        "INSERT INTO filing_authority (person_id, mode, filer, relationship, consent_basis,"
        " consent_note, inbox, created_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (person_id, mode, clean_filer,
         relationship, basis, clean_note, clean_inbox, now),
    )
    fid = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
    refresh_family_intake(con, person_id)
    return fid


def current_filer(con: sqlite3.Connection, person_id: int) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT * FROM filing_authority WHERE person_id = ? AND revoked_at_utc IS NULL "
        "ORDER BY id DESC LIMIT 1",
        (person_id,),
    ).fetchone()
    return dict(row) if row else None


def resolve_filing(con: sqlite3.Connection, person: dict[str, Any]) -> dict[str, Any]:
    """How a request for this person is filed: mode, letter sender, inbox, and any blocker."""
    laws = _laws_module()
    mode = default_filing_mode(person) if consent_ok(person.get("consent_basis")) else None  # explicit gate
    out: dict[str, Any] = {"mode": mode, "sender": None, "authority_id": None,
                           "inbox": None, "filer": None, "error": None, "tips": []}
    auth = current_filer(con, person["id"]) if out["mode"] else None
    if auth:
        out.update(mode=auth["mode"], authority_id=auth["id"], inbox=auth["inbox"], filer=auth["filer"])
    if out["mode"] is None:
        out["error"] = "consent is unconfirmed; do not file for this person"
        return out
    if out["mode"] == "household_inbox" and not out["inbox"]:
        out["inbox"] = person_inbox(con, person["id"])
    elif out["mode"] == "guardian" and not out["inbox"]:
        out["inbox"] = person_inbox(con, person["id"])
        if not out["inbox"]:
            prow = con.execute(
                "SELECT id FROM person WHERE relationship = 'self' ORDER BY id LIMIT 1"
            ).fetchone()
            if prow:
                out["inbox"] = person_inbox(con, int(prow["id"]))
    out["sender"] = laws.MODE_TO_SENDER[out["mode"]]
    if out["mode"] in ("guardian", "authorized_agent") and person.get("relationship") in FAMILY:
        out["tips"].append(HOUSEHOLD_TIP)
    return out


NAME_MAX = 120


def clean_name(name: str | None) -> str:
    """Collapse whitespace and drop control characters; cap the length."""
    kept = "".join(" " if ch.isspace() else ch for ch in (name or "") if ch.isspace() or ch.isprintable())
    return " ".join(kept.split())[:NAME_MAX].rstrip()


def broker_id_for(con: sqlite3.Connection, name: str) -> int:
    name = clean_name(name)
    if not name:
        raise ValueError("controller name is required")
    begin_write(con)
    # An older ledger can hold two spellings that differ only in case; the oldest row wins,
    # whichever index SQLite happens to scan.
    row = con.execute(
        "SELECT id FROM broker WHERE name = ? COLLATE NOCASE ORDER BY id LIMIT 1", (name,)
    ).fetchone()
    if row:
        return int(row[0])
    con.execute("INSERT INTO broker (name, channel) VALUES (?, 'privacy_request')", (name,))
    return int(con.execute("SELECT last_insert_rowid()").fetchone()[0])


def plan_law_request(
    con: sqlite3.Connection,
    person_id: int,
    *,
    rights: list[str],
    region: str | None = None,
    on: date | None = None,
    today: date | None = None,
    controller_covered: bool = False,
    force_universal: bool = False,
    packs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    laws = _laws_module()
    packs = packs if packs is not None else laws.load_packs()
    today = today or local_today()
    on = on or today
    person = law_person(con, person_id, filing=False)
    att = current_attestation(con, person_id)
    region = laws.normalize_region(region or (att or {}).get("region") or person.get("residency_region"))
    if (person.get("residency_country") or "US").upper() != "US" and not att:
        raise ValueError("person is not recorded as US-resident; use the non-US path")
    attested = bool(att and laws.normalize_region(att["region"]) == region)
    sel = laws.select_pack(packs, region, on=on, today=today, attested=attested,
                           controller_covered=controller_covered, force_universal=force_universal)
    filing = resolve_filing(con, person)
    sender = filing["sender"] or laws.CONSENT_TO_SENDER.get(person.get("consent_basis") or "self", "self")
    warnings = list(sel.warnings)
    if filing["error"]:
        warnings.append(filing["error"])
    warnings.extend(filing["tips"])
    if att and laws.normalize_region(att["region"]) != region:
        warnings.append(f"Attested region {att['region']} differs from {region}.")
    if laws.normalize_region(person.get("residency_region")) not in ("", region):
        warnings.append(f"Roster residency_region {person.get('residency_region')} differs from {region}.")
    unavailable = laws.unavailable_rights(sel.pack, rights)
    if unavailable:
        warnings.append(f"This law does not give a right to: {', '.join(unavailable)}. "
                        "Drop them with --rights, or use --universal.")
    blocked, unknown = laws.agent_check(sel.pack, rights, sender)
    if blocked:
        warnings.append(f"Agent may not submit under this law: {', '.join(blocked)}. Person sends those, or use --universal.")
    if unknown:
        warnings.append(f"unverified: whether an agent may submit {', '.join(unknown)} under this law.")
    if not sel.universal and "delete" in rights:
        note = sel.pack["deletion_scope"].get("note")
        if note:
            warnings.append(note)
    preview = [] if sel.universal else laws.compute_clocks(sel.pack, on, rights)
    return {
        "person_id": person_id, "region": region, "pack": sel.pack_ref,
        "universal": sel.universal, "reason": sel.reason, "rights": rights,
        "sender": sender, "filing_mode": filing["mode"], "filing_authority_id": filing["authority_id"],
        "filer": filing["filer"], "inbox": filing["inbox"],
        "filing_error": filing["error"],
        "attestation_id": att["id"] if attested else None,
        "warnings": warnings, "blocked": blocked,
        "assumptions": laws.assumptions(sel, sender=sender, controller_covered=controller_covered),
        "clocks_if_received": preview, "_selection": sel,
    }


def _insert_request_clock(con: sqlite3.Connection, req: dict[str, Any], clk: dict[str, Any],
                          role: str) -> int:
    notes = (
        f"privacy_request #{req['id']}; pack {req['pack_id']}@{req['pack_version']}; "
        f"residency attestation #{req['attestation_id']}; receipt {clk['start']}; "
        f"{clk['days']} {clk['day_type']} days; date-level clock (end of day UTC); "
        "assumes controller is subject to the law"
    )
    con.execute(
        "INSERT INTO clock (person_id, broker_id, kind, legal_basis, started_at_utc, due_at_utc,"
        " status, notes) VALUES (?, ?, 'legal_response', ?, ?, ?, 'open', ?)",
        (req["person_id"], req["broker_id"],
         f"{req['pack_id']}@{req['pack_version']} {clk['name']} ({clk['cite']})",
         f"{clk['start']}T00:00:00Z", f"{clk['due']}T23:59:59Z", notes),
    )
    cid = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
    con.execute("INSERT INTO privacy_request_clock (request_id, clock_id, role) VALUES (?, ?, ?)",
                (req["id"], cid, role))
    return cid


def _log_law_action(
    con: sqlite3.Connection,
    person_id: int,
    broker_id: int | None,
    action: str,
    request_id: int,
    result: str,
) -> None:
    """Append statutory privacy-request actions to action_log for evidence chronology and recap."""
    if not table_cols(con, "action_log"):
        return
    tz_row = con.execute("SELECT timezone FROM person WHERE id = ?", (person_id,)).fetchone()
    tz = str(tz_row[0]) if tz_row and tz_row[0] else None
    now = utc_iso()
    now_local = _reply_module().local_iso(now, tz)
    con.execute(
        "INSERT INTO action_log (person_id, listing_id, broker_id, actor, action, channel, "
        "request_id, result, evidence_path, listing_url, occurred_at_utc, occurred_at_local) "
        "VALUES (?, NULL, ?, 'agent', ?, 'privacy_request', ?, ?, NULL, NULL, ?, ?)",
        (person_id, broker_id, action, f"pr-{request_id}", result, now, now_local),
    )


def create_law_request(
    con: sqlite3.Connection,
    person_id: int,
    controller: str,
    *,
    rights: list[str],
    on: date | None = None,
    today: date | None = None,
    controller_covered: bool = False,
    force_universal: bool = False,
    received_on: str | None = None,
    packs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    begin_write(con)
    laws = _laws_module()
    # The name goes into the letter and the ledger: no ESC/OSC, bidi or line breaks.
    controller = check_text((controller or "").strip(), "Controller name")
    person = law_person(con, person_id, filing=True)
    plan = plan_law_request(con, person_id, rights=rights, on=on, today=today,
                            controller_covered=controller_covered,
                            force_universal=force_universal, packs=packs)
    sel = plan["_selection"]
    if plan["filing_error"]:
        raise ValueError(plan["filing_error"])
    try:
        tid, text = laws.render_request(sel, controller=clean_name(controller), name=person["legal_name"],
                                        rights=rights, sender=plan["sender"], reply_to=plan["inbox"])
    except laws.LawError as exc:
        raise ValueError(str(exc)) from exc
    bid = broker_id_for(con, controller)
    pack = sel.pack
    con.execute(
        "INSERT INTO privacy_request (person_id, broker_id, attestation_id, kind, region, pack_id,"
        " pack_version, law_version, universal, selection_reason, rights, sender, filing_mode,"
        " filing_authority_id, inbox, template_id, rendered_text, rendered_sha256, assumptions,"
        " created_at_utc) VALUES (?, ?, ?, 'request', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (person_id, bid, plan["attestation_id"], plan["region"], pack["pack_id"],
         pack["pack_version"], (pack.get("law") or {}).get("law_version"), int(sel.universal),
         sel.reason, json.dumps(rights), plan["sender"], plan["filing_mode"],
         plan["filing_authority_id"], plan["inbox"], tid, text, laws.sha256_text(text),
         json.dumps(plan["assumptions"]), utc_iso()),
    )
    rid = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
    _log_law_action(con, person_id, bid, "law_request", rid, f"{pack['pack_id']}@{pack['pack_version']} ({sel.reason})")
    out = {"id": rid, "text": text, "plan": plan, "clocks": []}
    if received_on is not None:
        out["clocks"] = law_request_event(con, rid, "received", received_on, packs=packs)["clocks"]
    return out


def get_law_request(con: sqlite3.Connection, request_id: int) -> dict[str, Any]:
    row = con.execute("SELECT * FROM privacy_request WHERE id = ?", (request_id,)).fetchone()
    if row is None:
        raise ValueError(f"no privacy request {request_id}")
    return dict(row)


def _tracking_pack(con: sqlite3.Connection, req: dict[str, Any],
                   packs: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """The pack to count clocks with, or (None, reason) when no legal clock may be opened."""
    if req["universal"]:
        return None, "voluntary request; no statutory clock"
    pack = packs.get(req["pack_id"])
    if not pack or pack.get("pack_version") != req["pack_version"]:
        return None, (f"pack {req['pack_id']}@{req['pack_version']} is no longer the loaded version; "
                      "re-plan before tracking a legal deadline")
    att = con.execute(
        "SELECT revoked_at_utc FROM residency_attestation WHERE id = ?", (req["attestation_id"],)
    ).fetchone() if req["attestation_id"] else None
    if att is None:
        return None, "no residency attestation on this request"
    return pack, ""


def law_request_event(con: sqlite3.Connection, request_id: int, event: str, on: str,
                      packs: dict[str, Any] | None = None) -> dict[str, Any]:
    begin_write(con)
    laws = _laws_module()
    packs = packs if packs is not None else laws.load_packs()
    day = laws.parse_date(on).isoformat()
    req = get_law_request(con, request_id)
    rights = json.loads(req["rights"])
    result: dict[str, Any] = {"request_id": request_id, "event": event, "clocks": [], "note": ""}
    if req["closed_on"] and event in ("received", "closed", "extended"):
        raise ValueError(f"request {request_id} was closed on {req['closed_on']}; no further events can be recorded")
    if event in ("extended", "closed") and req["received_on"] and day < req["received_on"]:
        raise ValueError(f"the {event} date {day} is earlier than the receipt date {req['received_on']}")
    if event == "received":
        if req["received_on"]:
            raise ValueError(f"request {request_id} already has a receipt date {req['received_on']}")
        pack, why = _tracking_pack(con, req, packs)
        if pack is not None and isinstance(pack.get("law"), dict):
            eff = pack["law"].get("effective_date")
            if isinstance(eff, str) and day < eff:
                raise ValueError(
                    f"receipt date {day} is before {pack['law']['name']} took effect on {eff}"
                )
        con.execute("UPDATE privacy_request SET received_on = ? WHERE id = ?", (day, request_id))
        req["received_on"] = day
        _log_law_action(con, int(req["person_id"]), req.get("broker_id"), "law_received", request_id, day)
        if pack is None:
            result["note"] = why
            return result
        if req["kind"] == "appeal":
            clocks = [laws.appeal_clock(pack, day)]
        else:
            clocks = laws.compute_clocks(pack, day, rights)
        for clk in clocks:
            _insert_request_clock(con, req, clk, clk["name"])
        result["clocks"] = clocks
        return result
    if event == "extended":
        if not req["received_on"]:
            raise ValueError("record the receipt date first")
        if req["closed_on"]:
            raise ValueError(f"request {request_id} was closed on {req['closed_on']}; an extension cannot reopen it")
        if req["extended_on"]:
            raise ValueError(f"request {request_id} already has an extension noticed {req['extended_on']}")
        pack, why = _tracking_pack(con, req, packs)
        if pack is None:
            result["note"] = why
            return result
        if req["kind"] == "appeal":
            if not pack["clocks"]["appeal"].get("extension"):
                raise ValueError(f"{pack['law']['name']} has no appeal extension")
            # Like the original request: notice must come within the initial appeal period.
            if day > laws.appeal_clock(pack, req["received_on"])["due"]:
                raise ValueError("extension notice came after the appeal response period; "
                                 "the original deadline stands")
            clocks = [laws.appeal_clock(pack, req["received_on"], extended=True)]
            replace = ("appeal",)
        else:
            if not laws.extension_allowed(pack, req["received_on"], day):
                raise ValueError("extension notice came after the initial response period; "
                                 "the original deadline stands")
            clocks = [c for c in laws.compute_clocks(pack, req["received_on"], rights, extended=True)
                      if c["name"] == "extended_response"]
            if not clocks:
                raise ValueError(f"{pack['law']['name']} has no extension for the selected rights")
            replace = ("response", "extended_response")
        con.execute(
            "UPDATE clock SET status = 'done', notes = COALESCE(notes, '') || ? WHERE id IN ("
            " SELECT clock_id FROM privacy_request_clock WHERE request_id = ? AND role IN ("
            + ",".join("?" * len(replace)) + ")) AND status IN ('open', 'overdue')",
            (f"; superseded by extension noticed {day}", request_id, *replace),
        )
        con.execute("UPDATE privacy_request SET extended_on = ? WHERE id = ?", (day, request_id))
        _log_law_action(con, int(req["person_id"]), req.get("broker_id"), "law_extended", request_id, day)
        for clk in clocks:
            _insert_request_clock(con, req, clk, clk["name"])
        result["clocks"] = clocks
        return result
    if event == "closed":
        con.execute(
            "UPDATE clock SET status = 'done' WHERE id IN (SELECT clock_id FROM privacy_request_clock"
            " WHERE request_id = ?) AND status IN ('open', 'overdue')",
            (request_id,),
        )
        con.execute("UPDATE privacy_request SET closed_on = ? WHERE id = ?", (day, request_id))
        _log_law_action(con, int(req["person_id"]), req.get("broker_id"), "law_closed", request_id, day)
        return result
    raise ValueError(f"unknown event {event!r}")


def create_law_appeal(con: sqlite3.Connection, request_id: int,
                      packs: dict[str, Any] | None = None) -> dict[str, Any]:
    begin_write(con)
    laws = _laws_module()
    packs = packs if packs is not None else laws.load_packs()
    req = get_law_request(con, request_id)
    if req["kind"] != "request":
        raise ValueError("appeal an original request, not an appeal")
    if not req["received_on"]:
        raise ValueError("record the receipt date of the original request first")
    pack, why = _tracking_pack(con, req, packs)
    if pack is None:
        raise ValueError(f"no statutory appeal: {why}")
    person = law_person(con, req["person_id"], filing=True)
    controller = con.execute("SELECT name FROM broker WHERE id = ?", (req["broker_id"],)).fetchone()[0]
    try:
        tid, text = laws.render_appeal(pack, req["region"], controller=controller,
                                       name=person["legal_name"], received_on=req["received_on"],
                                       sender=req["sender"], reply_to=req["inbox"])
    except laws.LawError as exc:
        raise ValueError(str(exc)) from exc
    con.execute(
        "INSERT INTO privacy_request (person_id, broker_id, attestation_id, kind, parent_request_id,"
        " region, pack_id, pack_version, law_version, universal, selection_reason, rights, sender,"
        " filing_mode, filing_authority_id, inbox, template_id, rendered_text, rendered_sha256,"
        " assumptions, created_at_utc)"
        " VALUES (?, ?, ?, 'appeal', ?, ?, ?, ?, ?, 0, 'state_pack', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (req["person_id"], req["broker_id"], req["attestation_id"], request_id, req["region"],
         req["pack_id"], req["pack_version"], req["law_version"], req["rights"], req["sender"],
         req["filing_mode"], req["filing_authority_id"], req["inbox"], tid, text, laws.sha256_text(text), req["assumptions"], utc_iso()),
    )
    rid = int(con.execute("SELECT last_insert_rowid()").fetchone()[0])
    _log_law_action(con, int(req["person_id"]), req.get("broker_id"), "law_appeal", rid, f"parent pr-{request_id}")
    # No address on file: the stored text keeps the bracketed placeholder, and the caller says so.
    return {"id": rid, "text": text, "needs_reply_address": not (req["inbox"] or "").strip()}


def _print_clocks(clocks: list[dict[str, Any]]) -> None:
    for c in clocks:
        print(f"  {c['name']}: due {c['due']} ({c['days']} {c['day_type']} days from {c['start']}; {c['cite']})")


def _filing_line(plan: dict[str, Any]) -> str:
    mode = plan.get("filing_mode")
    if mode == "household_inbox":
        return ("household inbox - filed as the person, in their own name, from their own inbox; "
                "verify/OTP links go there; not an authorized agent")
    if mode == "guardian":
        return "guardian - letter says a parent or guardian of a minor is sending it"
    if mode == "authorized_agent":
        return "authorized agent - per-state agent rules apply"
    if mode == "self":
        return "self"
    return "not allowed"


def cmd_record_filer(args: argparse.Namespace) -> int:
    db = _law_db(args)
    if db is None:
        return 1
    try:
        with connect(db, readonly=False) as con:
            fid = record_filer(con, args.person_id, mode=args.mode.replace("-", "_"),
                               filer=args.filer, inbox=args.inbox, note=args.note)
            con.commit()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(fid)
    return 0


def _law_db(args: argparse.Namespace) -> Path | None:
    db = args.workspace / "takedown.db"
    if not db.exists():
        print(f"missing {db} - run: ryd.py init --workspace {args.workspace}", file=sys.stderr)
        return None
    return db


def cmd_law_validate(args: argparse.Namespace) -> int:
    laws = _laws_module()
    results = laws.validate_dir(args.packs or laws.PACKS_DIR)
    bad = {k: v for k, v in results.items() if v}
    for name, errs in sorted(bad.items()):
        for err in errs:
            print(f"{name}: {err}", file=sys.stderr)
    for path in sorted((args.packs or laws.PACKS_DIR).glob("*.json")):
        try:
            for note in laws.pack_warnings(laws.load_pack_file(path)):
                print(f"{path.name}: warning: {note}", file=sys.stderr)
        except (OSError, ValueError, TypeError, RecursionError):  # malformed or pathologically nested pack
            pass
    print(f"{len(results) - len(bad)}/{len(results)} packs valid")
    return 1 if bad else 0


def cmd_attest_residency(args: argparse.Namespace) -> int:
    if not args.confirm:
        print("pass --confirm once the person (or their parent/agent) has stated their state of residence",
              file=sys.stderr)
        return 2
    db = _law_db(args)
    if db is None:
        return 1
    try:
        with connect(db, readonly=False) as con:
            aid = record_attestation(con, args.person_id, args.region, args.on)
            con.commit()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(aid)
    return 0


def cmd_law_plan(args: argparse.Namespace) -> int:
    laws = _laws_module()
    db = _law_db(args)
    if db is None:
        return 1
    try:
        rights = laws.parse_rights(args.rights)
        with connect(db, readonly=True) as con:
            plan = plan_law_request(con, args.person_id, rights=rights,
                                    on=laws.parse_date(args.on) if args.on is not None else None,
                                    controller_covered=args.controller_covered,
                                    force_universal=args.universal)
    except (ValueError, laws.LawError) as exc:
        print(exc, file=sys.stderr)
        return 1
    plan.pop("_selection")
    if args.json:
        print(json.dumps(plan, indent=2))
        return 0
    kind = "voluntary (universal)" if plan["universal"] else "state law"
    print(f"region {plan['region']}: {plan['pack']} - {kind}, reason {plan['reason']}")
    print(f"rights: {', '.join(plan['rights'])}")
    print(f"filing: {_filing_line(plan)}")
    for w in plan["warnings"]:
        print(f"! {w}")
    if plan["clocks_if_received"]:
        print("clocks if the controller receives it today:")
        _print_clocks(plan["clocks_if_received"])
    for a in plan["assumptions"]:
        print(f"- {a}")
    return 0


def cmd_law_request(args: argparse.Namespace) -> int:
    laws = _laws_module()
    db = _law_db(args)
    if db is None:
        return 1
    if args.out:
        try:
            check_out_path(args.out, args.workspace)
        except (ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    try:
        rights = laws.parse_rights(args.rights)
        if args.received:
            _reply_module().check_not_future(
                laws.parse_date(args.received), "received date", local_today())
        with connect(db, readonly=False) as con:
            out = create_law_request(con, args.person_id, args.controller, rights=rights,
                                     on=laws.parse_date(args.on) if args.on is not None else None,
                                     controller_covered=args.controller_covered,
                                     force_universal=args.universal, received_on=args.received)
            if args.out:
                # Write the letter before committing so a failed write rolls the
                # request back instead of leaving a row whose text was never shown.
                write_private_text(args.out, out["text"])
            con.commit()
    except (ValueError, laws.LawError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    plan = out["plan"]
    print(f"# privacy_request {out['id']} - {plan['pack']} ({plan['reason']})", file=sys.stderr)
    print(f"# filing: {_filing_line(plan)}", file=sys.stderr)
    for w in plan["warnings"]:
        print(f"# ! {w}", file=sys.stderr)
    if out["clocks"]:
        print("# clocks opened:", file=sys.stderr)
        for c in out["clocks"]:
            print(f"#   {c['name']} due {c['due']}", file=sys.stderr)
    print(args.out if args.out else out["text"])
    return 0


def cmd_law_event(args: argparse.Namespace) -> int:
    laws = _laws_module()
    db = _law_db(args)
    if db is None:
        return 1
    try:
        if args.date:
            parsed_event_date = laws.parse_date(args.date)
            if args.event in ("received", "extended", "closed"):
                label = {"received": "receipt date", "extended": "extension notice date", "closed": "close date"}[args.event]
                _reply_module().check_not_future(parsed_event_date, label, local_today())
        with connect(db, readonly=False) as con:
            if args.event == "appeal":
                if args.date is not None:
                    print(
                        "# note: --date is ignored when generating an appeal; record receipt later "
                        "with --event received --date YYYY-MM-DD",
                        file=sys.stderr,
                    )
                out = create_law_appeal(con, args.request_id)
                con.commit()
                print(f"# appeal privacy_request {out['id']}; record its receipt with --event received",
                      file=sys.stderr)
                if out.get("needs_reply_address"):
                    print("# needs you: no reply address is on file for this request, so the 'Reply to' line "
                          "is a bracketed placeholder. Fill the bracketed Reply to line before sending.",
                          file=sys.stderr)
                print(out["text"])
                return 0
            res = law_request_event(con, args.request_id, args.event,
                                    args.date if args.date is not None else local_today().isoformat())
            con.commit()
    except (ValueError, laws.LawError) as exc:
        print(exc, file=sys.stderr)
        return 1
    if res["note"]:
        print(f"no legal clock: {res['note']}")
    _print_clocks(res["clocks"])
    if not res["note"] and not res["clocks"]:
        print("ok")
    return 0


def _reply_db(args: argparse.Namespace) -> Path | None:
    db = _law_db(args)
    return db


def _resolve_reply_target(con: sqlite3.Connection, args: argparse.Namespace) -> tuple[int, int]:
    """Return (person_id, broker_id) from a case id or from explicit flags."""
    if getattr(args, "case_id", None):
        row = con.execute(
            "SELECT person_id, broker_id FROM broker_case WHERE id = ?", (args.case_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"no case {args.case_id}")
        if args.person_id and int(args.person_id) != int(row["person_id"]):
            raise ValueError("case belongs to a different person")
        if args.broker and args.broker.strip():
            bid = broker_id_for(con, args.broker.strip())
            if bid != int(row["broker_id"]):
                raise ValueError("case belongs to a different broker")
        return int(row["person_id"]), int(row["broker_id"])
    if not args.person_id or not args.broker:
        raise ValueError("pass --case-id, or --person-id and --broker")
    return int(args.person_id), broker_id_for(con, args.broker.strip())


def cmd_reply(args: argparse.Namespace) -> int:
    db = _reply_db(args)
    if db is None:
        return 1
    mod = _reply_module()
    try:
        text, from_domain = "", ""
        if args.filed and (args.file or args.text):
            raise ValueError("do not combine --filed with --text or --file")
        if args.filed and args.case_id:
            raise ValueError("--filed opens a new filed case and cannot be combined with --case-id")
        if args.file:
            text, from_domain = mod.read_message(args.file)
        elif args.text:
            text = args.text
        elif not args.filed:
            print("pass --text, --file, or --filed", file=sys.stderr)
            return 2
        today = mod.parse_day(args.on) if args.on is not None else mod.default_today()
        mod.check_not_future(today, "--on date", mod.default_today())
        with connect(db, readonly=False) as con:
            migrate(con)
            person_id, broker_id = _resolve_reply_target(con, args)
            if args.filed:
                if not args.received:
                    raise ValueError("pass --received YYYY-MM-DD, the date the broker got the request")
                out = mod.open_filed(
                    con, person_id=person_id, broker_id=broker_id, received_on=args.received,
                    today=today, listing_id=args.listing_id, request_id=args.request_id,
                    bind_sole_listing=args.listing_id is None,
                )
            else:
                out = mod.record_reply(
                    con, workspace=args.workspace, person_id=person_id, broker_id=broker_id,
                    text=text, today=today, received_on=args.received, listing_id=args.listing_id,
                    request_id=args.request_id, case_id=args.case_id, from_domain=from_domain,
                    bind_sole_listing=args.listing_id is None and args.case_id is None,
                )
            con.commit()
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.json:
        shown = {k: v for k, v in out.items() if k != "links"}
        shown["links"] = [
            {"host": link["host"], "ok_to_open": link["ok_to_open"], "reason": link["reason"]}
            for link in out.get("links") or []
        ]
        print(json.dumps(shown, indent=2, sort_keys=True))
    else:
        sys.stdout.write(mod.format_reply(out))
    return 0


def cmd_recheck(args: argparse.Namespace) -> int:
    db = _reply_db(args)
    if db is None:
        return 1
    mod = _reply_module()
    try:
        today = mod.parse_day(args.on) if args.on is not None else mod.default_today()
        mod.check_not_future(today, "--on date", mod.default_today())
        with connect(db, readonly=False) as con:
            migrate(con)
            out = mod.recheck(con, case_id=args.case_id, outcome=args.outcome, today=today, note=args.note or "")
            con.commit()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    out.pop("person", None)
    if args.json:
        print(json.dumps(out, indent=2, sort_keys=True))
    else:
        print(
            f"case {out['case_id']}: {out['previous_status']} -> {out['status']} ({out['action']}). "
            "Nothing was sent."
        )
    return 0


def cmd_mark_sent(args: argparse.Namespace) -> int:
    db = _reply_db(args)
    if db is None:
        return 1
    mod = _reply_module()
    try:
        today = mod.parse_day(args.on) if args.on is not None else mod.default_today()
        mod.check_not_future(today, "sent date", mod.default_today())
        with connect(db, readonly=False) as con:
            migrate(con)
            out = mod.mark_sent(con, case_id=args.case_id, today=today, step=args.step)
            con.commit()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(out, indent=2, sort_keys=True))
    else:
        print(out["note"])
        if out.get("due_on"):
            print(f"next due {out['due_on']}: {out['due_basis']}")
    return 0


def cmd_next(args: argparse.Namespace) -> int:
    db = _reply_db(args)
    if db is None:
        return 1
    mod = _reply_module()
    try:
        explicit_today = mod.parse_day(args.on) if args.on is not None else None
        with connect(db, readonly=False) as con:
            migrate(con)
            person_tz: str | None = None
            if args.person_id is not None:
                prow = con.execute(
                    "SELECT timezone FROM person WHERE id = ?", (args.person_id,)
                ).fetchone()
                if prow is None:
                    print(f"no person {args.person_id} in this workspace", file=sys.stderr)
                    return 1
                person_tz = str(prow[0]) if prow[0] else None
            effective_today = mod.person_today(person_tz) if person_tz else mod.default_today()
            persist = explicit_today is None or explicit_today == effective_today
            queue = mod.prepare_next(con, today=explicit_today, person_id=args.person_id, persist=persist)
            con.commit()
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    if not persist and explicit_today is not None:
        print(f"preview as of {explicit_today.isoformat()}: nothing saved", file=sys.stderr)
    if args.json:
        print(json.dumps(queue, indent=2, sort_keys=True))
    else:
        sys.stdout.write(mod.format_queue(queue))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ryd",
        description="remove-your-data workspace + localhost report dashboard",
        allow_abbrev=False,
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_sub(name: str, **kwargs: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, allow_abbrev=False, **kwargs)

    init_p = add_sub("init", help="create workspace and empty SQLite log")
    init_p.add_argument("--workspace", type=Path, required=True)
    init_p.set_defaults(func=cmd_init)

    serve_p = add_sub("serve", help="localhost HTML running report")
    serve_p.add_argument("--workspace", type=Path)
    serve_p.add_argument("--demo", action="store_true", help="seed fake data and serve")
    serve_p.add_argument("--host", default="127.0.0.1")
    serve_p.add_argument("--port", type=int, default=8765)
    serve_p.set_defaults(func=cmd_serve)

    exp = add_sub("export", help="write a static HTML snapshot")
    exp.add_argument("--workspace", type=Path, required=True)
    exp.add_argument("--out", type=Path)
    exp.set_defaults(func=cmd_export)

    csv_p = add_sub("export-csv", help="write evidence chronology CSV")
    csv_p.add_argument("--workspace", type=Path, required=True)
    csv_p.add_argument("--out", type=Path)
    csv_p.set_defaults(func=cmd_export_csv)

    ap = add_sub("add-person", help="add a family member or friend to the roster")
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--relationship", default="other", choices=[r for r in RELATIONSHIPS if r != "self"])
    ap.add_argument("--consent", default="unconfirmed", choices=[c for c in CONSENT if c != "self"])
    ap.add_argument("--country", help="two-letter country code if different from the primary person")
    ap.add_argument("--region", help="state or province code if different from the primary person, e.g. CA")
    ap.add_argument("--timezone", help="timezone if different from the primary person, e.g. America/Los_Angeles or Pacific")
    ap.add_argument("--deceased", action="store_true", help="mark as deceased relative (memorial/executor path only; blocks living-person opt-outs and CA DROP)")
    ap.set_defaults(func=cmd_add_person)

    up = add_sub("update-person", help="update one person's name, residency, timezone, consent, active, deceased, or DROP status")
    up.add_argument("--workspace", type=Path, required=True)
    up.add_argument("--person-id", type=_row_id, required=True)
    up.add_argument("--name")
    up.add_argument("--country", help="two-letter country code, e.g. US")
    up.add_argument("--region", help="state or province code, e.g. CA")
    up.add_argument("--timezone", help="IANA timezone or US zone name, e.g. America/New_York or Eastern")
    up.add_argument("--consent", choices=CONSENT)
    up.add_argument("--active", choices=("0", "1"))
    up.add_argument("--drop-filed", choices=("0", "1"))
    up.add_argument("--deceased", choices=("0", "1"), help="mark (1) or clear (0) deceased status on a family member")
    up.set_defaults(func=cmd_update_person)

    apr = add_sub("add-primary", help="create the primary person (SKILL.md section 1, intake)")
    apr.add_argument("--workspace", type=Path, required=True)
    apr.add_argument("--name", required=True)
    apr.add_argument("--country", default="US", help="two-letter country code (default US)")
    apr.add_argument("--region", help="state or province code, e.g. CA (required when --country is US)")
    apr.set_defaults(func=cmd_add_primary)

    ic = add_sub("intake-complete", help="mark the primary's intake finished (after intake questions)")
    ic.add_argument("--workspace", type=Path, required=True)
    ic.add_argument("--person-id", type=_row_id, required=True)
    ic.set_defaults(func=cmd_intake_complete)

    ai = add_sub("add-ident", help="add alias/address/phone/email to a person")
    ai.add_argument("--workspace", type=Path, required=True)
    ai.add_argument("--person-id", type=_row_id, required=True)
    ai.add_argument("--kind", required=True, choices=IDENT_KINDS)
    ai.add_argument("--value", required=True)
    ai.set_defaults(func=cmd_add_ident)

    al = add_sub("add-listing", help="record a listing the person confirmed is theirs")
    al.add_argument("--workspace", type=Path, required=True)
    al.add_argument("--person-id", type=_row_id, required=True)
    al.add_argument("--broker", required=True, help="site name as the person would say it, e.g. Whitepages")
    al.add_argument("--url", required=True, help="the listing's web address (kept in the private workspace)")
    al.add_argument("--status", choices=LISTING_STATUSES, default="found")
    al.add_argument("--found-via", help="how it was found, e.g. 'Google search' (optional)")
    al.add_argument("--pii-shown", help="what the listing shows, e.g. 'name, city, age range' (optional)")
    al.set_defaults(func=cmd_add_listing)

    pk = add_sub("pack", help="print search queries for consented people")
    pk.add_argument("--workspace", type=Path, required=True)
    pk.add_argument("--person-id", type=_row_id)
    pk.set_defaults(func=cmd_pack)

    sc = add_sub("serp-check", help="opt-in SerpApi multi-engine leftover check (watch-only)")
    sc.add_argument("--workspace", type=Path, required=True)
    sc.add_argument("--person-id", type=_row_id)
    sc.add_argument("--serpapi", action="store_true", help="opt in (needs SERPAPI_API_KEY)")
    sc.add_argument("--engines", help="comma list, e.g. google,bing,yahoo,duckduckgo")
    sc.add_argument("--allow-max", action="store_true")
    sc.set_defaults(func=cmd_serp_check)

    st = add_sub("settings", help="show or change household scan routine")
    st.add_argument("--workspace", type=Path, required=True)
    st.add_argument("--show", action="store_true")
    st.add_argument("--cadence")
    st.add_argument("--anonymity", choices=("dedicated", "personal", "max"))
    st.add_argument("--timezone")
    st.add_argument("--refresh", type=int, choices=(0, 15, 30, 60, 120))
    st.add_argument("--paused", choices=("0", "1"))
    st.add_argument("--apply-people", action="store_true")
    st.set_defaults(func=cmd_settings)

    rc = add_sub("recap", help="read-only session-start recap of the ledger (for agents)")
    rc.add_argument("--workspace", type=Path, required=True)
    rc.add_argument("--person-id", type=_row_id)
    rc.add_argument("--json", action="store_true")
    rc.add_argument("--names", choices=("label", "initials", "none"), default="label")
    rc.set_defaults(func=cmd_recap)

    rp = add_sub("report", help="chat-ready results: markdown (default), text, json, or PNG card")
    rp.add_argument("--workspace", type=Path, required=True)
    rp.add_argument("--person-id", type=_row_id)
    fmt = rp.add_mutually_exclusive_group()
    fmt.add_argument("--md", action="store_true")
    fmt.add_argument("--text", action="store_true")
    fmt.add_argument("--json", action="store_true")
    fmt.add_argument("--image", action="store_true", help="write a PNG summary card, print its path")
    rp.add_argument("--out", type=Path)
    rp.add_argument("--theme", choices=("light", "dark"), default="light")
    rp.add_argument("--names", choices=("label", "initials", "none"), default="label")
    rp.add_argument("--backend", choices=("auto", "pillow", "stdlib"), default="auto")
    rp.add_argument("--no-emoji", action="store_true")
    rp.set_defaults(func=cmd_report)

    ry = add_sub("reply", help="classify a broker reply and update the case")
    ry.add_argument("--workspace", type=Path, required=True)
    ry.add_argument("--case-id", type=_row_id)
    ry.add_argument("--person-id", type=_row_id)
    ry.add_argument("--broker")
    ry.add_argument("--listing-id", type=_row_id)
    ry.add_argument("--request-id", type=_row_id)
    ry.add_argument("--text", help="pasted reply text")
    ry.add_argument("--file", type=Path, help="a .eml or .txt reply")
    ry.add_argument("--received", help="YYYY-MM-DD the broker received the request")
    ry.add_argument("--on", help="YYYY-MM-DD the reply arrived (default today)")
    ry.add_argument("--filed", action="store_true", help="record a sent opt-out that has no reply yet")
    ry.add_argument("--json", action="store_true")
    ry.set_defaults(func=cmd_reply)

    rk = add_sub("recheck", help="record a fresh search or URL check")
    rk.add_argument("--workspace", type=Path, required=True)
    rk.add_argument("--case-id", type=_row_id, required=True)
    rk.add_argument("--outcome", required=True, choices=("missing", "present"))
    rk.add_argument("--on", help="YYYY-MM-DD of the check (default today)")
    rk.add_argument("--note", default="")
    rk.add_argument("--json", action="store_true")
    rk.set_defaults(func=cmd_recheck)

    ms = add_sub("mark-sent", help="record that the person sent the current draft")
    ms.add_argument("--workspace", type=Path, required=True)
    ms.add_argument("--case-id", type=_row_id, required=True)
    ms.add_argument("--step", choices=("follow_up", "final_notice", "regulator", "appeal"))
    ms.add_argument("--on", help="YYYY-MM-DD the person sent it (default today)")
    ms.add_argument("--json", action="store_true")
    ms.set_defaults(func=cmd_mark_sent)

    nx = add_sub("next", help="what's next: needs you, waiting, overdue, confirmed gone")
    nx.add_argument("--workspace", type=Path, required=True)
    nx.add_argument("--person-id", type=_row_id)
    nx.add_argument("--on", help="YYYY-MM-DD to plan as of (default today)")
    nx.add_argument("--json", action="store_true")
    nx.set_defaults(func=cmd_next)

    lv = add_sub("law-validate", help="check US state law packs against the schema")
    lv.add_argument("--packs", type=Path, help="pack directory (default laws/packs)")
    lv.set_defaults(func=cmd_law_validate)

    ar = add_sub("attest-residency", help="record the person's stated US state of residence")
    ar.add_argument("--workspace", type=Path, required=True)
    ar.add_argument("--person-id", type=_row_id, required=True)
    ar.add_argument("--region", required=True, help="two-letter state code or DC")
    ar.add_argument("--on", help="date stated, YYYY-MM-DD (default today)")
    ar.add_argument("--confirm", action="store_true", help="the person stated this residency")
    ar.set_defaults(func=cmd_attest_residency)

    rf = add_sub(
        "record-filer",
        help="optional: switch how a person's requests are filed (family default: household inbox)",
    )
    rf.add_argument("--workspace", type=Path, required=True)
    rf.add_argument("--person-id", type=_row_id, required=True)
    rf.add_argument("--mode", required=True,
                    choices=("self", "household_inbox", "household-inbox", "guardian",
                             "authorized_agent", "authorized-agent"))
    rf.add_argument("--filer", help="optional: who files, such as 'spouse'")
    rf.add_argument("--inbox", help="optional: the person's own email (default: their roster email)")
    rf.add_argument("--note", help="optional free-text note")
    rf.set_defaults(func=cmd_record_filer)

    lp = add_sub("law-plan", help="read-only: which law pack, wording and clocks apply")
    lp.add_argument("--workspace", type=Path, required=True)
    lp.add_argument("--person-id", type=_row_id, required=True)
    lp.add_argument("--rights", help="comma list: delete,opt_out,access,correct,portability")
    lp.add_argument("--on", help="planned send date, YYYY-MM-DD (default today)")
    lp.add_argument("--controller-covered", action="store_true",
                    help="person has a documented reason the controller meets a narrow law's thresholds")
    lp.add_argument("--universal", action="store_true", help="force the voluntary wording")
    lp.add_argument("--json", action="store_true")
    lp.set_defaults(func=cmd_law_plan)

    lr = add_sub("law-request", help="render a request for one controller and record the exact text")
    lr.add_argument("--workspace", type=Path, required=True)
    lr.add_argument("--person-id", type=_row_id, required=True)
    lr.add_argument("--controller", required=True, help="business or data broker name")
    lr.add_argument("--rights", help="comma list: delete,opt_out,access,correct,portability")
    lr.add_argument("--on", help="planned send date, YYYY-MM-DD (default today)")
    lr.add_argument("--controller-covered", action="store_true")
    lr.add_argument("--universal", action="store_true")
    lr.add_argument("--received", help="date the controller received it, if already known")
    lr.add_argument("--out", type=Path, help="write the text here (mode 600) instead of stdout")
    lr.set_defaults(func=cmd_law_request)

    le = add_sub("law-event", help="record receipt, extension notice, appeal, or closure")
    le.add_argument("--workspace", type=Path, required=True)
    le.add_argument("--request-id", type=_row_id, required=True)
    le.add_argument("--event", required=True, choices=("received", "extended", "appeal", "closed"))
    le.add_argument("--date", help="YYYY-MM-DD (default today)")
    le.set_defaults(func=cmd_law_event)
    return p


def _row_id(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid id: {value!r}") from None
    if not 1 <= n <= 2**63 - 1:
        raise argparse.ArgumentTypeError(f"id out of range (1..{2**63 - 1}): {value}")
    return n


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:  # a non-UTF-8 terminal must not turn a broker name into a crash
            stream.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError, OSError):
            pass
    os.umask(0o077)  # everything the CLI creates is owner-only, whatever the shell's umask
    args = build_parser().parse_args(argv)
    try:
        code = int(args.func(args))
        sys.stdout.flush()  # surface a closed reader (`| true`) here, not in the exit-time flush
        return code
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        # Python docs recipe: park stdout on devnull so the exit-time flush stays quiet.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (AttributeError, ValueError, OSError):
            pass
        return 1
    except (sqlite3.Error, OSError) as exc:  # includes FileNotFoundError, PermissionError
        if os.environ.get("RYD_DEBUG"):
            raise  # a programming error (e.g. "no such column") should show its traceback
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
