#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""US state law packs: load, validate, select, compute clocks, render requests.

Stdlib only. Packs are data files under ``laws/packs``. This module never decides
that a controller is legally covered; it records what was assumed. Not legal advice.
"""

from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from string import Template
from typing import Any

LAWS = Path(__file__).resolve().parent.parent / "laws"
PACKS_DIR = LAWS / "packs"
TEMPLATES_DIR = LAWS / "templates"
SCHEMA_VERSION = 1
UNIVERSAL_ID = "us-universal"

US_REGIONS = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware",
    "DC": "District of Columbia", "FL": "Florida", "GA": "Georgia", "HI": "Hawaii",
    "ID": "Idaho", "IL": "Illinois", "IN": "Indiana", "IA": "Iowa", "KS": "Kansas",
    "KY": "Kentucky", "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota", "MS": "Mississippi",
    "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma",
    "OR": "Oregon", "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington", "WV": "West Virginia",
    "WI": "Wisconsin", "WY": "Wyoming",
}
RIGHTS = ("access", "correct", "delete", "portability", "opt_out")
DEFAULT_RIGHTS = ("delete", "opt_out")
SENDERS = ("self", "household", "parent", "agent")
CONSENT_TO_SENDER = {"self": "self", "parent_of_minor": "parent", "authorized_agent": "agent"}

# Who files, and how. ``household_inbox`` (the default for family) files the person's own
# request, in their name, from their own inbox, so verify/OTP links land there. It is not
# authorized-agent filing.
FILING_MODES = ("self", "household_inbox", "guardian", "authorized_agent")
MODE_TO_SENDER = {"self": "self", "household_inbox": "household", "guardian": "parent",
                  "authorized_agent": "agent"}
SCOPES = ("all_personal_data", "provided_by_consumer", "collected_from_consumer", "unverified", "voluntary")
STATUSES = ("current", "superseded", "unverified")
DAY_TYPES = ("calendar", "business")
CLOCK_KEYS = ("response", "extension", "acknowledgement", "opt_out", "appeal")
TOP_KEYS = (
    "schema_version", "pack_id", "pack_version", "status", "supersedes", "superseded_by",
    "jurisdiction", "law", "verified_on", "review_by", "reviewer", "changelog", "sources",
    "applicability", "route", "rights", "deletion_scope", "clocks", "templates", "notes",
)
# ASCII digits and fullmatch only: ``\d`` accepts Unicode digits and ``$`` accepts a trailing newline.
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
SHA_RE = re.compile(r"[0-9a-f]{64}")
VERSION_RE = re.compile(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}(?:\.[0-9]+)?")
TEMPLATE_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
PACK_ID_RE = re.compile(r"us-(?:[a-z]{2}(?:-[a-z0-9]+)?|universal)")
ATTESTATIONS = ("residency",)
TERRITORIES = {"PR": "Puerto Rico", "GU": "Guam", "VI": "U.S. Virgin Islands",
               "AS": "American Samoa", "MP": "Northern Mariana Islands"}
LAW_KEYS = ("name", "citation", "law_version", "effective_date", "effective_date_source")
SOURCE_KEYS = ("id", "title", "url", "checked_on", "sha256", "supports")

# Placeholders each render function supplies; a template may use any subset.
UNIVERSAL_REQUEST_KEYS = frozenset({"controller", "rights_block", "sender_block", "name", "reply_to"})
# "resident_line" is the placeholder the pack-honouring renderer (fix/laws-render-honors-pack) fills in.
STATE_REQUEST_KEYS = frozenset({
    "controller", "state", "law_name", "citation", "rights_label", "rights_block", "scope_block",
    "timing_block", "appeal_block", "sender_block", "name", "reply_to", "resident_line",
})
APPEAL_KEYS = frozenset({
    "controller", "state", "law_name", "citation", "received_on", "timing_block", "sender_block",
    "name", "reply_to", "resident_line", "subject_request", "body_request", "appeal_verb",
})
ACK_RIGHTS = ("access", "correct", "delete", "portability")

RIGHT_LINES = {
    "access": "- Confirm whether you process my personal data, and give me access to it.",
    "correct": "- Correct inaccurate personal data about me.",
    "delete": "- Delete the personal data you hold about me.",
    "portability": "- Give me a copy of my personal data in a portable format.",
    "opt_out": "- Opt me out of the sale of my personal data, targeted advertising, and profiling.",
}
# When an agent or parent sends the letter, "me" would be the sender, so every line names the
# consumer instead: CONSUMER_WORDS in a state letter, PERSON_WORDS in the voluntary letter.
ON_BEHALF_SENDERS = ("agent", "parent")
CONSUMER_WORDS = {"who": "the consumer named below", "them": "the consumer", "whose": "the consumer's"}
PERSON_WORDS = {"who": "the person named below", "them": "the person", "whose": "the person's"}
RIGHT_LINES_ON_BEHALF = {
    "access": "- Confirm whether you process the personal data of {who}, and give {them} access to it.",
    "correct": "- Correct inaccurate personal data about {who}.",
    "delete": "- Delete the personal data you hold about {who}.",
    "portability": "- Give {who} a copy of {whose} personal data in a portable format.",
    "opt_out": "- Opt {who} out of the sale of {whose} personal data, targeted advertising, and profiling.",
}
RIGHT_LABELS = {
    "access": "access", "correct": "correction", "delete": "deletion",
    "portability": "copy", "opt_out": "opt-out",
}


class LawError(ValueError):
    """A request cannot be planned or rendered as asked."""


# ---------------------------------------------------------------- dates


DATE_MIN = date(1900, 1, 1)
DATE_MAX = date(2100, 12, 31)


def parse_date(value: str | date) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        d = value
    elif not isinstance(value, str) or not DATE_RE.fullmatch(value):
        raise LawError(f"expected YYYY-MM-DD, got {value!r}")
    else:
        try:
            d = date.fromisoformat(value)
        except ValueError:
            raise LawError(f"not a real calendar date: {value!r}") from None
    if not DATE_MIN <= d <= DATE_MAX:
        raise LawError(f"date out of supported range ({DATE_MIN} to {DATE_MAX}): {d}")
    return d


def _date_or_none(value: Any) -> date | None:
    try:
        return parse_date(value) if isinstance(value, str) else None
    except LawError:
        return None


def template_placeholders(text: str) -> tuple[set[str], list[str]]:
    """(names used, invalid placeholders) in a ``string.Template`` body."""
    names: set[str] = set()
    bad: list[str] = []
    for m in Template.pattern.finditer(text):
        name = m.group("named") or m.group("braced")
        if name:
            names.add(name)
        elif m.group("invalid") is not None:
            bad.append(m.group(0))
    return names, bad


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observed(d: date) -> date:
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def us_federal_holidays(year: int) -> set[date]:
    """US federal holidays as observed (5 U.S.C. 6103). Business-day assumption."""
    days = {
        _observed(date(year, 1, 1)),
        _nth_weekday(year, 1, 0, 3),   # Birthday of Martin Luther King, Jr.
        _nth_weekday(year, 2, 0, 3),   # Washington's Birthday
        _last_weekday(year, 5, 0),     # Memorial Day
        _observed(date(year, 7, 4)),
        _nth_weekday(year, 9, 0, 1),   # Labor Day
        _nth_weekday(year, 10, 0, 2),  # Columbus Day
        _observed(date(year, 11, 11)),
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
        _observed(date(year, 12, 25)),
    }
    if year >= 2021:  # Juneteenth became a federal holiday in 2021 (Pub. L. 117-17)
        days.add(_observed(date(year, 6, 19)))
    nxt = date(year + 1, 1, 1)
    if nxt.weekday() == 5:  # observed on Dec 31 of this year
        days.add(date(year, 12, 31))
    return days


def is_business_day(d: date) -> bool:
    return d.weekday() < 5 and d not in us_federal_holidays(d.year)


def add_days(start: date, days: int, day_type: str) -> date:
    """Day N after ``start``. The receipt day itself is day 0."""
    if day_type == "calendar":
        return start + timedelta(days=days)
    if day_type != "business":
        raise LawError(f"unknown day_type {day_type!r}")
    d, left = start, days
    step = 1 if left >= 0 else -1
    while left != 0:
        d += timedelta(days=step)
        if is_business_day(d):
            left -= step
    return d


# ---------------------------------------------------------------- packs


def load_pack_file(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load_packs(packs_dir: Path = PACKS_DIR) -> dict[str, dict[str, Any]]:
    packs: dict[str, dict[str, Any]] = {}
    for path in sorted(packs_dir.glob("*.json")):
        try:
            pack = load_pack_file(path)
        except (OSError, ValueError, RecursionError) as exc:  # unreadable, bad UTF-8, bad JSON, too deep
            raise LawError(f"law pack {path.name} is unreadable: {exc}") from None
        if not isinstance(pack, dict):
            raise LawError(f"law pack {path.name} is not a JSON object; run law-validate")
        pid = str(pack.get("pack_id") or path.stem)
        if pid in packs:
            raise LawError(f"duplicate law pack_id {pid!r} in {path.name}")
        packs[pid] = pack
    return packs


def _safe_template_path(tid: Any, templates_dir: Path) -> Path:
    """Resolve a template id strictly inside templates_dir (no traversal or symlinks)."""
    if not isinstance(tid, str) or not TEMPLATE_ID_RE.fullmatch(tid):
        raise LawError(f"invalid template id: {tid!r}")
    base = templates_dir.resolve()
    candidate = templates_dir / f"{tid}.txt"
    if candidate.is_symlink():
        raise LawError(f"template must not be a symlink: {tid!r}")
    resolved = candidate.resolve()
    if resolved.parent != base:
        raise LawError(f"template escapes templates dir: {tid!r}")
    return resolved


def _clock_errors(name: str, clk: Any, source_ids: set[str]) -> list[str]:
    errs: list[str] = []
    if not isinstance(clk, dict):
        return [f"clocks.{name} must be an object or null"]
    days = clk.get("days")
    if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 366:
        errs.append(f"clocks.{name}.days must be an integer 1-366")
    if clk.get("day_type") not in DAY_TYPES:
        errs.append(f"clocks.{name}.day_type must be one of {DAY_TYPES}")
    src = clk.get("source")
    if not isinstance(src, str) or src not in source_ids:
        errs.append(f"clocks.{name}.source must name a source id")
    if not isinstance(clk.get("cite"), str) or not clk["cite"].strip():
        errs.append(f"clocks.{name}.cite is required")
    if "notice_within_initial_period" in clk and not isinstance(clk["notice_within_initial_period"], bool):
        errs.append(f"clocks.{name}.notice_within_initial_period must be bool")
    return errs


def validate_pack(pack: Any, filename: str | None = None,
                  templates_dir: Path = TEMPLATES_DIR) -> list[str]:
    """Return a list of problems. Empty list means the pack is usable."""
    if not isinstance(pack, dict):
        return ["pack must be a JSON object"]
    errs: list[str] = []
    missing = [k for k in TOP_KEYS if k not in pack]
    if missing:
        return [f"missing keys: {', '.join(missing)}"]
    extra = sorted(set(pack) - set(TOP_KEYS))
    if extra:
        errs.append(f"unknown keys: {', '.join(extra)}")
    sv = pack["schema_version"]
    if type(sv) is not int or sv != SCHEMA_VERSION:
        errs.append(f"schema_version must be {SCHEMA_VERSION}")
    pid = pack["pack_id"]
    if not isinstance(pid, str) or not PACK_ID_RE.fullmatch(pid):
        errs.append("pack_id must look like us-xx, us-xx-<suffix> (a replacing law) or us-universal")
    if filename and Path(filename).stem != pid:
        errs.append(f"file name {filename} does not match pack_id {pid}")
    if not isinstance(pack["pack_version"], str) or not VERSION_RE.fullmatch(pack["pack_version"]):
        errs.append("pack_version must be YYYY.MM.DD[.n]")
    if pack["status"] not in STATUSES:
        errs.append(f"status must be one of {STATUSES}")
    for link_key in ("supersedes", "superseded_by"):
        lv = pack[link_key]
        if lv is not None and (not isinstance(lv, str) or not lv.strip()):
            errs.append(f"{link_key} must be a non-empty string or null")
    if pack["status"] == "superseded" and (not isinstance(pack["superseded_by"], str) or not pack["superseded_by"].strip()):
        errs.append("superseded pack must name superseded_by")
    verified = _date_or_none(pack["verified_on"])
    review = _date_or_none(pack["review_by"])
    for key, val in (("verified_on", verified), ("review_by", review)):
        if val is None:
            errs.append(f"{key} must be a real date, YYYY-MM-DD")
    if verified and review and review <= verified:
        errs.append("review_by must be after verified_on")
    jur = pack["jurisdiction"]
    universal = pid == UNIVERSAL_ID
    if isinstance(jur, dict) and not str(jur.get("name") or "").strip():
        errs.append("jurisdiction.name is required")
    if not isinstance(jur, dict) or jur.get("country") != "US":
        errs.append("jurisdiction.country must be US")
    elif universal:
        if jur.get("region") != "*":
            errs.append("universal pack region must be *")
    elif not isinstance(jur.get("region"), str) or jur["region"] not in US_REGIONS or pid.split("-")[1] != jur["region"].lower():
        errs.append("jurisdiction.region must be a US state code matching pack_id")
    rev = pack["reviewer"]
    if (not isinstance(rev, dict) or not str(rev.get("handle") or "").strip()
            or not str(rev.get("role") or "").strip() or not isinstance(rev.get("legal_review"), bool)):
        errs.append("reviewer needs handle, role and legal_review (bool)")
    log = pack["changelog"]
    if not isinstance(log, list) or not log:
        errs.append("changelog must be a non-empty list")
    else:
        for i, e in enumerate(log):
            if not isinstance(e, dict):
                errs.append(f"changelog[{i}] must be an object")
                continue
            if not str(e.get("version") or "").strip():
                errs.append(f"changelog[{i}].version is required")
            if not str(e.get("change") or "").strip():
                errs.append(f"changelog[{i}].change is required")
            if _date_or_none(e.get("date")) is None:
                errs.append(f"changelog[{i}].date must be a real date, YYYY-MM-DD")
        if not any(isinstance(e, dict) and e.get("version") == pack["pack_version"] for e in log):
            errs.append("changelog needs an entry for pack_version")
    sources = pack["sources"]
    source_ids: set[str] = set()
    if not isinstance(sources, list):
        errs.append("sources must be a list")
        sources = []
    for i, s in enumerate(sources):
        if not isinstance(s, dict):
            errs.append(f"sources[{i}] must be an object")
            continue
        sid = s.get("id")
        if not isinstance(sid, str) or not sid.strip() or sid in source_ids:
            errs.append(f"sources[{i}].id missing or duplicate")
        else:
            source_ids.add(sid)
        raw_url = s.get("url")
        url_ok = False
        if isinstance(raw_url, str) and raw_url.startswith("https://") and not any(c.isspace() for c in raw_url):
            try:
                url_ok = bool(urlsplit(raw_url).netloc)
            except ValueError:
                url_ok = False
        if not url_ok:
            errs.append(f"sources[{i}].url must be an https URL with a host")
        checked = _date_or_none(s.get("checked_on"))
        if checked is None:
            errs.append(f"sources[{i}].checked_on must be a real date, YYYY-MM-DD")
        elif verified and checked > verified:
            errs.append(f"sources[{i}].checked_on must not be after verified_on")
        if not isinstance(s.get("sha256"), str) or not SHA_RE.fullmatch(s["sha256"]):
            errs.append(f"sources[{i}].sha256 must be 64 lowercase hex")
        if not isinstance(s.get("title"), str) or not s["title"].strip():
            errs.append(f"sources[{i}].title is required")
        sup = s.get("supports")
        if not isinstance(sup, list) or not all(isinstance(x, str) and x for x in sup):
            errs.append(f"sources[{i}].supports must be a list of strings")
        extra_s = sorted(set(s) - set(SOURCE_KEYS))
        if extra_s:
            errs.append(f"sources[{i}] has unknown keys: {', '.join(extra_s)}")
    app = pack["applicability"]
    if not isinstance(app, dict) or not isinstance(app.get("narrow"), bool) or not app.get("summary"):
        errs.append("applicability needs summary and narrow (bool)")
    else:
        if (not isinstance(app.get("attestations_required"), list)
                or any(a not in ATTESTATIONS for a in app["attestations_required"])):
            errs.append(f"applicability.attestations_required must be a list drawn from {ATTESTATIONS}")
        if "source" in app and app["source"] is not None:
            if not isinstance(app["source"], str) or app["source"] not in source_ids:
                errs.append("applicability.source must name a source id")
    if pack["route"] not in (None, "drop_first"):
        errs.append("route must be null or drop_first")
    rights = pack["rights"]
    if not isinstance(rights, dict) or set(rights) != set(RIGHTS):
        errs.append(f"rights must have exactly {RIGHTS}")
    else:
        for name, r in rights.items():
            if not isinstance(r, dict) or not isinstance(r.get("available"), bool):
                errs.append(f"rights.{name}.available must be bool")
            elif "authorized_agent" not in r or not (r["authorized_agent"] is None or isinstance(r["authorized_agent"], bool)):
                errs.append(f"rights.{name}.authorized_agent must be true, false or null")
    scope = pack["deletion_scope"]
    if not isinstance(scope, dict) or scope.get("value") not in SCOPES:
        errs.append(f"deletion_scope.value must be one of {SCOPES}")
    elif not universal and (not isinstance(scope.get("source"), str) or scope.get("source") not in source_ids):
        errs.append("deletion_scope.source must name a source id")
    clocks = pack["clocks"]
    if not isinstance(clocks, dict) or set(clocks) != set(CLOCK_KEYS):
        errs.append(f"clocks must have exactly {CLOCK_KEYS}")
    else:
        if universal:
            for k in ("response", "extension", "acknowledgement", "opt_out"):
                if clocks[k] is not None:
                    errs.append(f"universal pack must not set clocks.{k}")
        else:
            for k in ("response", "extension"):
                if clocks[k] is None:
                    errs.append(f"clocks.{k} is required")
        for k in ("response", "extension", "acknowledgement", "opt_out"):
            if clocks[k] is not None:
                errs.extend(_clock_errors(k, clocks[k], source_ids))
        ap = clocks["appeal"]
        if not isinstance(ap, dict) or not isinstance(ap.get("available"), bool):
            errs.append("clocks.appeal.available must be bool")
        elif ap["available"]:
            if universal:
                errs.append("universal pack cannot have an appeal clock")
            errs.extend(_clock_errors("appeal.response", ap.get("response"), source_ids))
            if ap.get("extension") is not None:
                errs.extend(_clock_errors("appeal.extension", ap["extension"], source_ids))
            if "days" in ap or isinstance(ap.get("consumer_filing_window"), int):
                errs.append("appeal filing window must not be a number (statutes say reasonable period)")
    law = pack["law"]
    if universal:
        if law is not None or sources:
            errs.append("universal pack must have law null and no sources")
    elif not isinstance(law, dict):
        errs.append("law must be an object")
    else:
        for k in LAW_KEYS:
            if not isinstance(law.get(k), str) or not law[k].strip():
                errs.append(f"law.{k} is required")
        extra_l = sorted(set(law) - set(LAW_KEYS))
        if extra_l:
            errs.append(f"law has unknown keys: {', '.join(extra_l)}")
        if law.get("effective_date") and _date_or_none(law["effective_date"]) is None:
            errs.append("law.effective_date must be a real date, YYYY-MM-DD")
        eds = law.get("effective_date_source")
        if eds and (not isinstance(eds, str) or eds not in source_ids):
            errs.append("law.effective_date_source must name a source id")
    tpl = pack["templates"]
    if not isinstance(tpl, dict) or not tpl.get("request"):
        errs.append("templates.request is required")
    else:
        if "appeal" not in tpl:
            errs.append("templates.appeal key is required (use null if no appeal)")
        for k in ("request", "appeal"):
            tid = tpl.get(k)
            if tid is None:
                continue
            try:
                tpath = _safe_template_path(tid, templates_dir)
            except LawError as exc:
                errs.append(f"templates.{k}: {exc}")
                continue
            if not tpath.is_file():
                errs.append(f"templates.{k} {tid} has no file")
            else:
                allowed = (APPEAL_KEYS if k == "appeal" else
                           UNIVERSAL_REQUEST_KEYS if universal else STATE_REQUEST_KEYS)
                used, bad = template_placeholders(tpath.read_text(encoding="utf-8"))
                if used - allowed:
                    errs.append(f"templates.{k} {tid} uses placeholders the renderer does not supply: "
                                f"{', '.join(sorted(used - allowed))}")
                if bad:
                    errs.append(f"templates.{k} {tid} has invalid placeholders: {', '.join(bad)}")
        if universal:
            try:
                ob_path = _safe_template_path(UNIVERSAL_ON_BEHALF_TEMPLATE, templates_dir)
            except LawError as exc:
                errs.append(f"templates.on_behalf: {exc}")
            else:
                if not ob_path.is_file():
                    errs.append(f"templates.on_behalf {UNIVERSAL_ON_BEHALF_TEMPLATE} has no file")
                else:
                    used, bad = template_placeholders(ob_path.read_text(encoding="utf-8"))
                    if used - UNIVERSAL_REQUEST_KEYS:
                        errs.append(f"templates.on_behalf {UNIVERSAL_ON_BEHALF_TEMPLATE} uses placeholders "
                                    f"the renderer does not supply: {', '.join(sorted(used - UNIVERSAL_REQUEST_KEYS))}")
                    if bad:
                        errs.append(f"templates.on_behalf {UNIVERSAL_ON_BEHALF_TEMPLATE} has invalid placeholders: "
                                    f"{', '.join(bad)}")
        if not universal and isinstance(clocks, dict) and isinstance(clocks.get("appeal"), dict) \
                and clocks["appeal"].get("available") and not tpl.get("appeal"):
            errs.append("templates.appeal is required when an appeal exists")
    if not isinstance(pack["notes"], list) or not all(isinstance(n, str) for n in pack["notes"]):
        errs.append("notes must be a list of strings")
    return errs


def pack_warnings(pack: Any) -> list[str]:
    """Consistency notes that need a human source check but do not make a pack unusable."""
    out: list[str] = []
    law = pack.get("law") if isinstance(pack, dict) else None
    if not isinstance(law, dict):
        return out
    sources = pack.get("sources")
    if not isinstance(sources, list):
        return out
    eds = law.get("effective_date_source")
    if not isinstance(eds, str):
        return out
    src = {
        s["id"]: s for s in sources
        if isinstance(s, dict) and isinstance(s.get("id"), str)
    }.get(eds)
    if src is not None and "effective_date" not in (src.get("supports") or []):
        out.append(f"law.effective_date_source {src['id']} does not list effective_date in its supports; "
                   "re-read the source, then add it or name the source that states the date")
    return out


def validate_dir(packs_dir: Path = PACKS_DIR, templates_dir: Path = TEMPLATES_DIR) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    packs: dict[str, dict[str, Any]] = {}
    for path in sorted(packs_dir.glob("*.json")):
        try:
            pack = load_pack_file(path)
        except (OSError, ValueError, RecursionError) as exc:  # ValueError covers bad UTF-8 and JSON
            out[path.name] = [f"unreadable: {exc}"]
            continue
        out[path.name] = validate_pack(pack, path.name, templates_dir)
        if isinstance(pack, dict) and isinstance(pack.get("pack_id"), str):
            packs[pack["pack_id"]] = pack
    if UNIVERSAL_ID not in packs:
        out.setdefault("(set)", []).append("us-universal pack is missing")
    for pid, pack in packs.items():
        nxt = pack.get("superseded_by")
        if not nxt:
            continue
        if not isinstance(nxt, str) or nxt not in packs:
            out.setdefault(f"{pid}.json", []).append(f"superseded_by {nxt} not found")
            continue
        if nxt == UNIVERSAL_ID:
            out.setdefault(f"{pid}.json", []).append("superseded_by cannot target us-universal")
            continue
        cur_reg = (pack.get("jurisdiction") or {}).get("region")
        nxt_reg = (packs[nxt].get("jurisdiction") or {}).get("region")
        if cur_reg and nxt_reg and cur_reg != nxt_reg:
            out.setdefault(f"{pid}.json", []).append(
                f"superseded_by {nxt} targets region {nxt_reg}, expected {cur_reg}"
            )
    return out


# ---------------------------------------------------------------- selection


@dataclass
class Selection:
    region: str
    pack: dict[str, Any]
    universal: bool
    reason: str
    warnings: list[str] = field(default_factory=list)

    @property
    def pack_ref(self) -> str:
        return f"{self.pack['pack_id']}@{self.pack['pack_version']}"


def is_stale(pack: dict[str, Any], today: date) -> bool:
    return today > parse_date(pack["review_by"])


def normalize_region(value: Any) -> str:
    """Strip and upper-case a US region code. Non-ASCII input is left as typed so it
    is rejected (str.upper() would fold 'ın' to 'IN' and 'ſc' to 'SC')."""
    text = str(value or "").strip()
    return text.upper() if text.isascii() else text


def select_pack(
    packs: dict[str, dict[str, Any]],
    region: str,
    *,
    on: date,
    today: date,
    attested: bool,
    controller_covered: bool = False,
    force_universal: bool = False,
) -> Selection:
    """Pick the state pack, or fall back to universal wording with a reason."""
    region = normalize_region(region)
    if region in TERRITORIES:
        raise LawError(f"{region} ({TERRITORIES[region]}) is a US territory; there is no law pack "
                       "for US territories yet")
    if region not in US_REGIONS:
        raise LawError(f"{region or '(none)'} is not a US state or DC; use the non-US path")
    universal = packs.get(UNIVERSAL_ID)
    if universal is None:
        raise LawError("us-universal pack is missing")

    def fallback(reason: str, *warn: str) -> Selection:
        return Selection(region, universal, True, reason, list(warn))

    if force_universal:
        return fallback("requested_universal")
    pack = packs.get(f"us-{region.lower()}")
    hops = 0
    while pack and pack.get("status") == "superseded" and hops < 5:
        nxt_id = pack.get("superseded_by")
        nxt = packs.get(nxt_id) if isinstance(nxt_id, str) else None
        if not nxt or nxt.get("pack_id") == UNIVERSAL_ID or (nxt.get("jurisdiction") or {}).get("region") != region:
            return fallback("superseded", f"{pack['pack_id']}@{pack['pack_version']} is superseded and its replacement is missing")
        pack, hops = nxt, hops + 1
    if not pack:
        return fallback("no_pack", f"No law pack for {US_REGIONS[region]}; using voluntary wording.")
    if pack.get("status") != "current":
        return fallback(pack.get("status", "unverified"), f"{pack['pack_id']} is not marked current.")
    if validate_pack(pack):
        return fallback("invalid_pack", f"{pack['pack_id']} failed validation.")
    if is_stale(pack, today):
        return fallback("stale", f"{pack['pack_id']} review date {pack['review_by']} has passed; re-verify before citing it.")
    if on < parse_date(pack["law"]["effective_date"]):
        return fallback("not_yet_effective", f"{pack['law']['name']} is not in effect until {pack['law']['effective_date']}.")
    if not attested:
        return fallback("no_attestation", f"No residency attestation for {US_REGIONS[region]}; record one with attest-residency.")
    if pack["applicability"]["narrow"] and not controller_covered:
        return fallback("narrow_law", pack["applicability"]["summary"])
    sel = Selection(region, pack, False, "state_pack")
    if pack.get("route") == "drop_first":
        sel.warnings.append("California resident: file CA DROP first (SKILL.md section 8). Use this for businesses DROP does not reach.")
    return sel


# ---------------------------------------------------------------- clocks


def _clock(name: str, start: date, clk: dict[str, Any], pack: dict[str, Any], *,
           extra_days: int = 0, extra_type: str = "calendar") -> dict[str, Any]:
    due = add_days(start, clk["days"], clk["day_type"])
    if extra_days:
        due = add_days(due, extra_days, extra_type)
    src = {s["id"]: s for s in pack["sources"]}.get(clk["source"], {})
    day_type = clk["day_type"] if not extra_days or extra_type == clk["day_type"] \
        else f"{clk['day_type']}+{extra_type}"
    return {
        "name": name, "start": start.isoformat(), "due": due.isoformat(),
        "days": clk["days"] + extra_days, "day_type": day_type,
        "cite": clk["cite"], "source_url": src.get("url"),
    }


def compute_clocks(pack: dict[str, Any], received_on: date | str,
                   rights: list[str] | tuple[str, ...], *, extended: bool = False) -> list[dict[str, Any]]:
    """Statutory clocks counted from the controller's receipt date."""
    received = parse_date(received_on)
    c = pack["clocks"]
    if c.get("response") is None:
        return []
    out: list[dict[str, Any]] = []
    if c.get("acknowledgement") and any(r in ACK_RIGHTS for r in rights):
        out.append(_clock("acknowledgement", received, c["acknowledgement"], pack))
    if c.get("opt_out") and "opt_out" in rights:
        out.append(_clock("opt_out", received, c["opt_out"], pack))
    resp_rights = [r for r in rights if not (r == "opt_out" and c.get("opt_out"))]
    if resp_rights:
        if extended:
            ext = c["extension"]
            row = _clock("extended_response", received, c["response"], pack, extra_days=ext["days"],
                         extra_type=ext["day_type"])
            row["cite"] = f"{c['response']['cite']}; extension {ext['cite']}"
            out.append(row)
        else:
            out.append(_clock("response", received, c["response"], pack))
    return out


def extension_allowed(pack: dict[str, Any], received_on: date | str, notice_on: date | str) -> bool:
    """An extension counts only if the controller gave notice within the first period."""
    resp = pack["clocks"]["response"]
    if resp is None:
        return False
    rec = parse_date(received_on)
    not_on = parse_date(notice_on)
    if not_on < rec:
        return False
    ext = pack["clocks"].get("extension") or {}
    if ext.get("notice_within_initial_period") is False:
        return True  # the pack says notice may come after the first period
    initial_due = add_days(rec, resp["days"], resp["day_type"])
    return not_on <= initial_due


def appeal_clock(pack: dict[str, Any], appeal_received_on: date | str, *,
                 extended: bool = False) -> dict[str, Any]:
    ap = pack["clocks"]["appeal"]
    if not ap.get("available"):
        raise LawError(f"{pack['pack_id']} has no statutory appeal: {ap.get('note', '')}".strip())
    start = parse_date(appeal_received_on)
    if extended:
        if not ap.get("extension"):
            raise LawError(f"{pack['pack_id']} appeal has no extension")
        row = _clock("appeal_extended", start, ap["response"], pack, extra_days=ap["extension"]["days"],
                     extra_type=ap["extension"]["day_type"])
        return row
    return _clock("appeal", start, ap["response"], pack)


# ---------------------------------------------------------------- agents


def agent_check(pack: dict[str, Any], rights: list[str], sender: str) -> tuple[list[str], list[str]]:
    """(blocked, unknown) rights for an authorized-agent sender under a state pack."""
    if sender != "agent" or pack["pack_id"] == UNIVERSAL_ID:
        return [], []
    blocked = [r for r in rights if pack["rights"][r]["authorized_agent"] is False]
    unknown = [r for r in rights if pack["rights"][r]["authorized_agent"] is None]
    return blocked, unknown


def unavailable_rights(pack: dict[str, Any], rights: list[str]) -> list[str]:
    """Rights the pack says the law does not give (``rights.<r>.available`` is false)."""
    if pack["pack_id"] == UNIVERSAL_ID:
        return []
    return [r for r in rights if not pack["rights"][r]["available"]]


def check_filing(*, mode: str, self_filer: bool) -> list[str]:
    """Errors for an optional filing note; empty when it may be used."""
    if mode not in FILING_MODES:
        return [f"mode must be one of {', '.join(FILING_MODES)}"]
    if (mode == "self") != self_filer:
        return ["mode self is only for the person filing their own request"]
    return []


def parse_rights(raw: str | None) -> list[str]:
    if not raw:
        return list(DEFAULT_RIGHTS)
    out: list[str] = []
    for part in raw.split(","):
        r = part.strip().lower().replace("-", "_")
        if r not in RIGHTS:
            raise LawError(f"unknown right {part!r}; choose from {', '.join(RIGHTS)}")
        if r not in out:
            out.append(r)
    return out


# ---------------------------------------------------------------- rendering


def _template(tid: str, templates_dir: Path) -> Template:
    return Template(_safe_template_path(tid, templates_dir).read_text(encoding="utf-8"))


def _sender_block(sender: str, universal: bool) -> str:
    if sender == "household":
        return ""  # the subject's own request, in their own words; no agent or helper language
    if sender == "parent":
        return ("I am the parent or legal guardian of the minor named below and am sending "
                "this on their behalf.")
    if sender == "agent":
        if universal:
            return "I am helping the person named below send this request, with their permission."
        return ("I am sending this as the consumer's authorized agent. I can provide proof of "
                "my authority on request.")
    return "I am sending this request myself."


def _resident_line(sender: str, state: str) -> str:
    """Residency statement in the right voice: first person only when the person sends it."""
    if sender in ("agent", "parent"):
        return f"The consumer is a resident of {state}."
    return f"I am a resident of {state}."


def _on_behalf(sender: str) -> bool:
    """True when the sender is not the person the data is about (agent or parent)."""
    return sender in ON_BEHALF_SENDERS


def _right_lines(rights: list[str], sender: str, words: dict[str, str]) -> str:
    if _on_behalf(sender):
        return "\n".join(RIGHT_LINES_ON_BEHALF[r].format(**words) for r in rights)
    return "\n".join(RIGHT_LINES[r] for r in rights)


def _scope_block(pack: dict[str, Any], rights: list[str], sender: str = "self") -> str:
    if "delete" not in rights:
        return ""
    scope = pack["deletion_scope"]["value"]
    if _on_behalf(sender):
        provided, collected, about = "the consumer provided to you", "you collected from the consumer", "the consumer"
        their = "the consumer's"
    else:
        provided, collected, about, their = "I provided to you", "you collected from me", "me", "my"
    if scope in ("provided_by_consumer", "collected_from_consumer"):
        what = provided if scope == "provided_by_consumer" else collected
        return (f"\nThe deletion right in that law may cover only personal data {what}. I also ask "
                f"you, voluntarily, to delete personal data about {about} that you obtained from other "
                f"sources, and to opt {about} out of any sale or sharing of it.\n")
    if pack["jurisdiction"]["region"] == "OR":
        return (f"\nIf you obtained {their} data from another source and keep a minimal record instead "
                f"of deleting it, please also opt {about} out of any processing of it beyond that record.\n")
    return ""


def _timing_block(pack: dict[str, Any], rights: list[str], sender: str = "self") -> str:
    c = pack["clocks"]
    resp, ext = c["response"], c["extension"]
    resp_rights = [r for r in rights if not (r == "opt_out" and c.get("opt_out"))]
    lines: list[str] = []
    if resp_rights:
        unit = "business days" if resp["day_type"] == "business" else "days"
        ext_unit = "business days" if ext["day_type"] == "business" else "days"
        told = "the consumer" if _on_behalf(sender) else "me"
        notice = (f", if it tells {told} within the first {resp['days']} {unit}"
                  if ext.get("notice_within_initial_period", True) else "")
        lines.append(
            f"\nAs I read that law, a controller responds within {resp['days']} {unit} of receiving "
            f"a request and may extend that once by up to {ext['days']} more {ext_unit} when reasonably "
            f"necessary{notice}."
        )
    if c.get("acknowledgement") and any(r in ACK_RIGHTS for r in rights):
        a = c["acknowledgement"]
        prefix = "" if lines else "\nAs I read that law, a controller "
        if prefix:
            lines.append(f"{prefix}confirms receipt within {a['days']} {a['day_type']} days.")
        else:
            lines.append(f"It also confirms receipt within {a['days']} {a['day_type']} days.")
    if c.get("opt_out") and "opt_out" in rights:
        o = c["opt_out"]
        if lines:
            lines.append(f"Opt-out requests are acted on within {o['days']} {o['day_type']} days.")
        else:
            lines.append(f"\nAs I read that law, opt-out requests are acted on within {o['days']} {o['day_type']} days.")
    return (" ".join(lines) + "\n") if lines else ""


def _appeal_block(pack: dict[str, Any]) -> str:
    if pack["clocks"]["appeal"].get("available"):
        return "\nIf you decline to act on any part of this request, please tell me why and how to appeal.\n"
    return ""


def _tidy(text: str) -> str:
    return re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"


REPLY_PLACEHOLDER = "[contact address the person chose for this request]"
# Voluntary wording for an agent or parent: the same placeholders, about "the person named below".
UNIVERSAL_ON_BEHALF_TEMPLATE = "us-universal-request-on-behalf-v1"


def render_request(sel: Selection, *, controller: str, name: str, rights: list[str],
                   sender: str, reply_to: str | None = None,
                   templates_dir: Path = TEMPLATES_DIR) -> tuple[str, str]:
    """Return (template_id, text)."""
    if sender not in SENDERS:
        raise LawError(f"sender must be one of {SENDERS}")
    pack = sel.pack
    tid = pack["templates"]["request"]
    if sel.universal:
        if _on_behalf(sender):
            # The voluntary template speaks as the person ("about me"); an agent or parent is not.
            tid = UNIVERSAL_ON_BEHALF_TEMPLATE
        rights_block = _right_lines(rights, sender, PERSON_WORDS)
        text = _template(tid, templates_dir).substitute(
            controller=controller, rights_block="Specifically:\n" + rights_block,
            sender_block=_sender_block(sender, True), name=name,
            reply_to=reply_to or REPLY_PLACEHOLDER,
        )
        return tid, _tidy(text)
    unavailable = unavailable_rights(pack, rights)
    if unavailable:
        raise LawError(
            f"{pack['law']['name']} does not give a right to: {', '.join(unavailable)}. "
            "Drop them with --rights, or use --universal for a voluntary request."
        )
    blocked, _unknown = agent_check(pack, rights, sender)
    if blocked:
        raise LawError(
            f"{pack['law']['name']} does not let an authorized agent submit: {', '.join(blocked)}. "
            "Have the person send those themselves, drop them with --rights, or use --universal."
        )
    text = _template(tid, templates_dir).substitute(
        controller=controller, state=US_REGIONS[sel.region], law_name=pack["law"]["name"],
        resident_line=_resident_line(sender, US_REGIONS[sel.region]),
        citation=pack["law"]["citation"],
        rights_label=", ".join(RIGHT_LABELS[r] for r in rights),
        rights_block=_right_lines(rights, sender, CONSUMER_WORDS),
        scope_block=_scope_block(pack, rights, sender),
        timing_block=_timing_block(pack, rights, sender), appeal_block=_appeal_block(pack),
        sender_block=_sender_block(sender, False), name=name,
        reply_to=reply_to or REPLY_PLACEHOLDER,
    )
    return tid, _tidy(text)


def render_appeal(pack: dict[str, Any], region: str, *, controller: str, name: str,
                  received_on: str, sender: str, reply_to: str | None = None,
                  templates_dir: Path = TEMPLATES_DIR) -> tuple[str, str]:
    if sender not in SENDERS:
        raise LawError(f"sender must be one of {SENDERS}")
    region = normalize_region(region)
    if region not in US_REGIONS:
        raise LawError(f"region {region!r} is not a US state or DC")
    received_iso = parse_date(received_on).isoformat()
    ap = pack["clocks"]["appeal"]
    if not ap.get("available"):
        raise LawError(f"{pack['pack_id']} has no statutory appeal")
    tid = pack["templates"]["appeal"]
    r = ap["response"]
    told = "the consumer" if _on_behalf(sender) else "me"
    resp_unit = "business days" if r.get("day_type") == "business" else "days"
    timing = (f"As I read that law, a controller tells {told} in writing what it did in response to an "
              f"appeal within {r['days']} {resp_unit} of receiving it")
    if ap.get("extension"):
        ext_unit = "business days" if ap["extension"]["day_type"] == "business" else "days"
        timing += f", and may extend that by up to {ap['extension']['days']} more {ext_unit} when reasonably necessary"
    timing += ".\n"
    subject_req = "the consumer's privacy request" if _on_behalf(sender) else "my consumer privacy request"
    body_req = "the consumer's request" if _on_behalf(sender) else "my request"
    appeal_verb = "I appeal on the consumer's behalf" if _on_behalf(sender) else "I appeal"
    text = _template(tid, templates_dir).substitute(
        controller=controller, state=US_REGIONS[region], law_name=pack["law"]["name"],
        resident_line=_resident_line(sender, US_REGIONS[region]),
        subject_request=subject_req, body_request=body_req, appeal_verb=appeal_verb,
        citation=pack["law"]["citation"], received_on=received_iso, timing_block=timing,
        sender_block=_sender_block(sender, False), name=name,
        reply_to=reply_to or REPLY_PLACEHOLDER,
    )
    return tid, _tidy(text)


def assumptions(sel: Selection, *, sender: str, controller_covered: bool) -> list[str]:
    out = ["Not legal advice. Wording and clocks come from the pack, not from a lawyer."]
    if sender == "household":
        out.append("Filed in the person's own name from their own inbox by a household helper; "
                   "not an authorized-agent filing.")
    if sel.universal:
        out.append(f"Voluntary request ({sel.reason}); no statutory deadline is tracked.")
        return out
    p = sel.pack
    out.append(f"Pack {sel.pack_ref}, law {p['law']['name']} {p['law']['law_version']}, verified {p['verified_on']}.")
    out.append("Assumes the controller is subject to the law; not checked against its thresholds or exemptions."
               if not controller_covered else
               "User asserted the controller is subject to the law; not independently checked.")
    out.append("Clocks count from the date the controller received the request, as recorded by the user.")
    days = {c["day_type"] for c in p["clocks"].values() if isinstance(c, dict) and "day_type" in c}
    ap = p["clocks"].get("appeal")
    if isinstance(ap, dict) and ap.get("available"):
        for sub in (ap.get("response"), ap.get("extension")):
            if isinstance(sub, dict) and "day_type" in sub:
                days.add(sub["day_type"])
    if "business" in days:
        out.append("Business days skip weekends and US federal holidays; state holidays are not modeled.")
    if sender == "agent":
        out.append("Sent by an authorized agent; controller may verify the agent's authority.")
    return out


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
