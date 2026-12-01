#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
"""Broker reply classification, next step, and proof of removal. Stdlib only.

A broker message is classified by keyword rules. ``removed`` becomes
``claimed_removed`` on the case. The public listing becomes ``gone`` only
after ``recheck`` records that a fresh look found it missing. Nothing here
sends mail. Drafts are marked awaiting approval until ``mark_sent``.

Not legal advice. Statutory dates come from the law packs in ``ryd_laws``.
Anything the packs do not support is labeled unverified.
"""

from __future__ import annotations

import email
import hashlib
import json
import os
import re
import stat
from datetime import date, datetime, timedelta, timezone
from email import policy
from pathlib import Path
from string import Template
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates"
NOT_LEGAL = "This is not legal advice."

REPLY_CLASSES = (
    "bounced",
    "needs_id",
    "no_record",
    "refused",
    "removed",
    "verify_link",
    "use_form",
    "needs_more_info",
    "acknowledged",
    "unknown",
)

# First matching class wins. Phrases are lowercase substrings.
RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("bounced", (
        "undeliverable",
        "delivery status notification",
        "mail delivery failed",
        "delivery has failed",
        "delivery failure",
        "mailbox unavailable",
        "mailbox full",
        "recipient address rejected",
        "message was not delivered",
        "returned to sender",
        "this is a permanent error",
        "[dsn] multipart/report",
    )),
    ("needs_id", (
        "government id",
        "government-issued",
        "driver's license",
        "drivers license",
        "driver license",
        "passport",
        "social security",
        "photo id",
        "copy of your id",
        "upload a copy of your id",
        "identification document",
        "state-issued id",
    )),
    ("no_record", (
        "no record",
        "no records",
        "unable to locate",
        "could not locate",
        "no matching record",
        "does not match any",
        "not in our database",
        "we have no information",
        "no listing found",
        "could not find a listing",
        "not found in our",
    )),
    ("refused", (
        "request is denied",
        "request has been denied",
        "we deny your",
        "will not delete",
        "cannot comply",
        "unable to comply",
        "not required to delete",
        "we must decline",
        "request has been rejected",
        "we are refusing",
        "legal basis for denial",
        "we are unable to delete",
        "cannot delete",
        "unable to delete",
    )),
    ("removed", (
        "has been removed",
        "have been removed",
        "successfully removed",
        "we have removed",
        "we removed your",
        "has been deleted",
        "we have deleted",
        "successfully deleted",
        "opt-out is complete",
        "opt out is complete",
        "suppression is complete",
        "profile has been removed",
        "information has been deleted",
        "request has been completed",
        "erasure is complete",
    )),
    ("verify_link", (
        "verify your email",
        "confirm your email",
        "confirmation link",
        "click the link",
        "click this link",
        "verify your request",
        "verification code",
        "one-time code",
        "one time code",
        "confirm your opt-out",
        "confirm your opt out",
        "complete your verification",
    )),
    ("use_form", (
        "opt-out form",
        "opt out form",
        "please use our form",
        "use the form",
        "online form",
        "privacy request form",
        "submit the form",
        "web form",
        "suppression form",
    )),
    ("needs_more_info", (
        "more information",
        "additional information",
        "please provide",
        "please reply with",
        "insufficient information",
        "more details",
        "please clarify",
        "we need the following",
    )),
    ("acknowledged", (
        "we have received",
        "we received your",
        "has been received",
        "request has been received",
        "under review",
        "being processed",
        "is being processed",
        "we will respond",
        "reference number",
        "ticket number",
        "thank you for contacting",
        "we are reviewing",
    )),
)

REMOVED_BLOCK = (
    "not been removed",
    "not been deleted",
    "has not been",
    "could not be removed",
    "unable to remove",
    "not removed",
    "cannot remove",
    "could not remove",
    "could not delete",
    "not deleted",
)

SHORTENERS = frozenset({
    "bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "buff.ly",
    "rebrand.ly", "is.gd", "tiny.cc", "rb.gy",
})

ID_GUIDANCE = (
    "Do not request a government ID, passport, driver license, Social Security number, or payment card.",
    "Safer alternatives: answer with only the name, city, and listing URL already on the public page, or use the broker's own opt-out form.",
    "If a form demands an identity document or a payment card, stop and let the person decide. The agent does not collect or send either one.",
)
VERIFY_GUIDANCE = (
    "Open a link only after its host matches the broker's own domain (the opt-out host or the listing host stored on the case).",
    "Do not open shorteners, other domains, or any link whose host is unverified.",
    "Do not type a password. Complete a confirm click only on a host that matched.",
)
UNKNOWN_GUIDANCE = (
    "Ask the user what this reply means.",
    "No removal, refusal, or deadline was inferred.",
)

BUCKETS = ("needs_you", "waiting", "overdue", "gone")
BUCKET_LABEL = {
    "needs_you": "Needs you",
    "waiting": "Waiting on broker",
    "overdue": "Overdue",
    "gone": "Confirmed gone",
}
DRAFT_BY_RUNG = {0: "follow_up", 1: "final_notice", 2: "regulator"}
# Playbook site window used as a recheck-by date. Not a statutory deadline.
RECHECK_DAYS = 7
# Nudge when no statute applies. Not a legal deadline and not an automatic letter.
UNVERIFIED_REMINDER_DAYS = 14
RELIST_DAYS = 90
URL_RE = re.compile(r"https?://[^\s<>\"']+")
STATUS_FOR = {
    "removed": "claimed_removed",
    "no_record": "needs_you",
    "needs_id": "needs_you",
    "use_form": "needs_you",
    "verify_link": "needs_you",
    "needs_more_info": "needs_you",
    "bounced": "needs_you",
    "acknowledged": "waiting",
    "refused": "needs_you",
    "unknown": "needs_you",
}


def _laws():
    import ryd_laws  # noqa: PLC0415
    return ryd_laws


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_day(value: str | date | None, fallback: date | None = None) -> date:
    laws = _laws()
    if value is None:
        if fallback is None:
            raise ValueError("missing date")
        return fallback
    return laws.parse_date(value)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize(text: str) -> str:
    text = text.replace("\u2014", " ").replace("\u2013", " ").replace("\u2019", "'")
    text = text.lower()
    return re.sub(r"\s+", " ", text).strip()


def strip_dashes(text: str) -> str:
    """User-facing letters use commas where a source template used a dash."""
    return text.replace("\u2014", ", ").replace("\u2013", ", ").replace("--", ", ")


def classify(text: str) -> dict[str, Any]:
    """Return the winning class, the phrases that fired, and any other hits."""
    low = normalize(text or "")
    hits: list[tuple[str, str]] = []
    blocked_removed = any(phrase in low for phrase in REMOVED_BLOCK)
    for cls, phrases in RULES:
        for phrase in phrases:
            if phrase not in low:
                continue
            if cls == "removed" and blocked_removed:
                continue
            hits.append((cls, phrase))
    if not hits:
        return {
            "reply_class": "unknown",
            "matched_phrases": [],
            "also_matched": [],
            "explanation": "No rule matched. Ask the user what the reply means.",
        }
    winner = hits[0][0]
    matched = [phrase for cls, phrase in hits if cls == winner]
    also: list[dict[str, str]] = []
    seen: set[str] = set()
    for cls, phrase in hits:
        if cls == winner or cls in seen:
            continue
        seen.add(cls)
        also.append({"reply_class": cls, "phrase": phrase})
    explanation = f"Class {winner} from: " + "; ".join(matched) + "."
    if also:
        explanation += " Also matched: " + ", ".join(
            f"{row['reply_class']} ({row['phrase']})" for row in also
        ) + "."
    return {
        "reply_class": winner,
        "matched_phrases": matched,
        "also_matched": also,
        "explanation": explanation,
    }


def status_for(result: dict[str, Any]) -> str:
    """Map a classification to a case status. Removal is a claim, not gone."""
    winner = result["reply_class"]
    also = {row["reply_class"] for row in result.get("also_matched") or []}
    if winner in ("bounced", "needs_id", "no_record", "refused", "unknown"):
        return STATUS_FOR[winner]
    if winner == "removed" or "removed" in also:
        return "claimed_removed"
    return STATUS_FOR[winner]


def parse_eml(raw: bytes) -> tuple[str, str]:
    msg = email.message_from_bytes(raw, policy=policy.default)
    subject = str(msg.get("subject") or "")
    from_domain = ""
    sender = str(msg.get("from") or "")
    if "@" in sender:
        from_domain = sender.rsplit("@", 1)[-1].strip().strip(">").lower()
    ctype = (msg.get_content_type() or "").lower()
    chunks = [f"Subject: {subject}"]
    if ctype.startswith("multipart/report"):
        chunks.append("[dsn] multipart/report")
    if msg.is_multipart():
        plain, html = [], []
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            try:
                payload = part.get_content()
            except Exception:
                payload = ""
            if not isinstance(payload, str):
                continue
            kind = part.get_content_type()
            if kind == "text/plain":
                plain.append(payload)
            elif kind == "text/html":
                html.append(re.sub(r"<[^>]+>", " ", payload))
        chunks.append("\n".join(plain or html))
    else:
        try:
            body = msg.get_content()
        except Exception:
            body = raw.decode("utf-8", errors="replace")
        if not isinstance(body, str):
            body = raw.decode("utf-8", errors="replace")
        if msg.get_content_type() == "text/html":
            body = re.sub(r"<[^>]+>", " ", body)
        chunks.append(body)
    return "\n".join(chunks), from_domain


def read_message(path: Path) -> tuple[str, str]:
    if not path.is_file():
        raise ValueError(f"reply file not found: {path}")
    raw = path.read_bytes()
    name = path.name.lower()
    head = raw[:800].lstrip()
    looks_eml = name.endswith(".eml") or head.lower().startswith((b"from:", b"return-path:", b"subject:", b"received:"))
    if looks_eml:
        return parse_eml(raw)
    return raw.decode("utf-8", errors="replace"), ""


def _host(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower().strip(".")
    except ValueError:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def registrable(host: str) -> str:
    host = host.lower().strip(".")
    if host.startswith("www."):
        host = host[4:]
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host


def extract_urls(text: str) -> list[str]:
    out = []
    for match in URL_RE.findall(text or ""):
        url = match.rstrip(").,;]>")
        if url not in out:
            out.append(url)
    return out


def check_links(text: str, allowed_urls: list[str]) -> list[dict[str, Any]]:
    """Say which links an agent may open. Official broker hosts only."""
    allowed = {registrable(_host(url)) for url in allowed_urls if _host(url)}
    allowed.discard("")
    rows = []
    for url in extract_urls(text):
        host = _host(url)
        reg = registrable(host)
        if not host:
            rows.append({"url": url, "host": "", "ok_to_open": False, "reason": "unparsed host"})
            continue
        if reg in SHORTENERS or host in SHORTENERS:
            rows.append({
                "url": url, "host": host, "ok_to_open": False,
                "reason": "shortener; do not open",
            })
            continue
        if not allowed:
            rows.append({
                "url": url, "host": host, "ok_to_open": False,
                "reason": "broker domain unverified; do not open until it is checked against the broker's official site",
            })
            continue
        if reg in allowed:
            rows.append({
                "url": url, "host": host, "ok_to_open": True,
                "reason": "host matches the broker domain on the case",
            })
        else:
            rows.append({
                "url": url, "host": host, "ok_to_open": False,
                "reason": "host does not match the broker domain on the case",
            })
    return rows


def guidance_for(result: dict[str, Any], links: list[dict[str, Any]]) -> list[str]:
    cls = result["reply_class"]
    also = {row["reply_class"] for row in result.get("also_matched") or []}
    lines: list[str] = []
    if cls == "needs_id" or "needs_id" in also:
        lines.extend(ID_GUIDANCE)
    if cls == "verify_link" or "verify_link" in also or links:
        lines.extend(VERIFY_GUIDANCE)
        for link in links:
            flag = "open only if you re-check the host" if link["ok_to_open"] else "do not open"
            lines.append(f"{flag}: {link['host'] or link['url']} ({link['reason']})")
    if cls == "unknown":
        lines.extend(UNKNOWN_GUIDANCE)
    if cls == "use_form":
        lines.append("Use the broker opt-out URL stored on the case. Do not follow a form link from the email unless its host matched.")
    if cls == "bounced":
        lines.append("The message did not arrive. Ask the person which mailbox to use, or file the broker's own form. Do not keep resending to a dead address.")
    if cls == "needs_more_info":
        lines.append("Ask the person before adding anything that was not already on the public listing. Do not add an ID number or a payment card.")
    if cls == "no_record":
        lines.append("Recheck the live listing. A no-record reply is not gone while the page still shows the person.")
    if cls == "removed" or "removed" in also:
        lines.append("This is a claim, not proof. Recheck the live listing or search result before the case can become gone.")
    if cls == "refused":
        lines.append("Do not send a new letter until the person approves a draft.")
    if cls == "acknowledged":
        lines.append("An acknowledgement is not a deletion. Wait out the response clock, then escalate if there is still no substantive answer.")
    return lines


def _pick_clock(pack: dict[str, Any], received: date, rights: list[str], extended: bool) -> dict[str, Any] | None:
    laws = _laws()
    clocks = laws.compute_clocks(pack, received, rights, extended=extended)
    for name in ("extended_response", "response", "opt_out", "acknowledgement"):
        for clk in clocks:
            if clk["name"] == name:
                return clk
    return clocks[0] if clocks else None


def statutory_deadline(
    *,
    region: str,
    received_on: date | None,
    today: date,
    attested: bool,
    rights: list[str],
    extended: bool = False,
    universal: bool = False,
    pack_id: str | None = None,
    pack_version: str | None = None,
) -> dict[str, Any]:
    """Deadline from the loaded pack, or an unverified result with a reason."""
    laws = _laws()
    empty = {
        "due_on": None, "verified": False, "basis": "", "days": None,
        "day_type": None, "cite": None, "pack_ref": None, "reason": "",
    }
    if received_on is None:
        empty["basis"] = "unverified: no receipt date, so no statutory clock"
        empty["reason"] = "no_receipt"
        return empty
    if universal:
        empty["basis"] = "unverified: voluntary request; the universal pack sets no statutory clock"
        empty["reason"] = "universal"
        return empty
    packs = laws.load_packs()
    try:
        sel = laws.select_pack(
            packs, region, on=received_on, today=today, attested=attested,
        )
    except laws.LawError as exc:
        empty["basis"] = f"unverified: {exc}"
        empty["reason"] = "law_error"
        return empty
    if sel.universal:
        empty["basis"] = f"unverified: {sel.reason}"
        empty["reason"] = sel.reason
        empty["pack_ref"] = sel.pack_ref
        return empty
    pack = sel.pack
    if pack_id and (pack.get("pack_id") != pack_id or pack.get("pack_version") != pack_version):
        empty["basis"] = (
            f"unverified: request used {pack_id}@{pack_version}, "
            f"loaded pack is {sel.pack_ref}"
        )
        empty["reason"] = "pack_mismatch"
        empty["pack_ref"] = sel.pack_ref
        return empty
    clk = _pick_clock(pack, received_on, rights, extended)
    if clk is None:
        empty["basis"] = f"unverified: {sel.pack_ref} has no response clock"
        empty["reason"] = "no_clock"
        empty["pack_ref"] = sel.pack_ref
        return empty
    return {
        "due_on": clk["due"],
        "verified": True,
        "basis": (
            f"statutory {clk['name']}: {clk['days']} {clk['day_type']} days "
            f"from {clk['start']} ({clk['cite']}; {sel.pack_ref})"
        ),
        "days": clk["days"] if clk["name"] != "extended_response" else pack["clocks"]["response"]["days"],
        "day_type": clk["day_type"] if clk["name"] != "extended_response" else pack["clocks"]["response"]["day_type"],
        "cite": clk["cite"],
        "pack_ref": sel.pack_ref,
        "reason": "state_pack",
        "clock_name": clk["name"],
    }


def escalation_due(anchor: date, days: int, day_type: str) -> date:
    """Same length as the pack clock. A later rung is operational, not a second statute."""
    return _laws().add_days(anchor, days, day_type)


def appeal_available(region: str, received_on: date | None, today: date, attested: bool) -> tuple[bool, str]:
    if received_on is None:
        return False, "unverified: no receipt date, so no appeal clock"
    laws = _laws()
    try:
        sel = laws.select_pack(laws.load_packs(), region, on=received_on, today=today, attested=attested)
    except laws.LawError as exc:
        return False, f"unverified: {exc}"
    if sel.universal:
        return False, f"unverified: {sel.reason}; no statutory appeal"
    ap = sel.pack["clocks"].get("appeal") or {}
    if ap.get("available"):
        return True, f"appeal in {sel.pack_ref}"
    note = ap.get("note") or "this pack has no statutory appeal"
    return False, note


def appeal_reminder(region: str, received_on: date | None, sent_on: date, attested: bool) -> tuple[str, str]:
    """Reminder date for an appeal the person sent, in calendar days from the send date.

    The statutory appeal clock runs from the controller's receipt of the appeal, which is not
    recorded, so this is always unverified. The pack is read as of the send date so the date
    does not move later.
    """
    why = "no receipt date"
    if received_on is not None:
        laws = _laws()
        try:
            sel = laws.select_pack(laws.load_packs(), region, on=received_on, today=sent_on, attested=attested)
        except laws.LawError as exc:
            sel, why = None, str(exc)
        if sel is not None and sel.universal:
            why = sel.reason
        elif sel is not None:
            resp = (sel.pack["clocks"].get("appeal") or {}).get("response") or {}
            if resp.get("days"):
                due = sent_on + timedelta(days=int(resp["days"]))
                return due.isoformat(), (
                    f"unverified: operational appeal reminder, {resp['days']} calendar days from "
                    f"{sent_on.isoformat()} (the {sel.pack_ref} appeal response length"
                    + (f", {resp['cite']}" if resp.get("cite") else "")
                    + "), counted from the send date. The statutory appeal clock runs from the "
                    "controller's receipt of the appeal, which is not recorded."
                )
            why = f"{sel.pack_ref} has no appeal response length"
    due = sent_on + timedelta(days=UNVERIFIED_REMINDER_DAYS)
    return due.isoformat(), (
        f"unverified: {why}. Operational reminder {UNVERIFIED_REMINDER_DAYS} calendar days after the "
        f"appeal was sent on {sent_on.isoformat()}, not a statutory deadline."
    )


def _due_in(due_on: str | None, today: date) -> str:
    if not due_on:
        return "-"
    delta = (date.fromisoformat(due_on) - today).days
    if delta < 0:
        return f"{-delta}d overdue"
    if delta == 0:
        return "today"
    return f"in {delta}d"


def _reminder(received_on: str | None) -> str | None:
    if not received_on:
        return None
    return (date.fromisoformat(received_on) + timedelta(days=UNVERIFIED_REMINDER_DAYS)).isoformat()


def plan_case(row: dict[str, Any], today: date) -> dict[str, Any]:
    """Read-only next step for one case or one privacy request."""
    received = date.fromisoformat(row["received_on"]) if row.get("received_on") else None
    attested = bool(row.get("attested_region") and row.get("region")
                    and row["attested_region"] == row.get("region"))
    deadline = statutory_deadline(
        region=row.get("region") or "",
        received_on=received,
        today=today,
        attested=attested,
        rights=list(row.get("rights") or ["delete", "opt_out"]),
        extended=bool(row.get("extended")),
        universal=bool(row.get("universal")),
        pack_id=row.get("pack_id"),
        pack_version=row.get("pack_version"),
    )
    rung = int(row.get("silence_rung") or 0)
    status = row.get("status") or "waiting"
    reply_class = row.get("reply_class")
    due_on = deadline["due_on"]
    basis = deadline["basis"]
    verified = bool(deadline["verified"])
    if rung > 0 and row.get("wait_anchor") and row.get("wait_days") and row.get("wait_day_type"):
        due_on = escalation_due(
            date.fromisoformat(row["wait_anchor"]), int(row["wait_days"]), row["wait_day_type"],
        ).isoformat()
        basis = (
            f"operational escalation, {row['wait_days']} {row['wait_day_type']} days "
            f"from {row['wait_anchor']} using the pack response length"
            + (f" ({row['wait_cite']})" if row.get("wait_cite") else "")
            + ". Whether the statute requires another period is unverified."
        )
        verified = False
    passed = bool(due_on) and today > date.fromisoformat(due_on)
    reminder = _reminder(row.get("received_on"))
    reminder_passed = bool(reminder) and today > date.fromisoformat(reminder)
    draft_kind = None
    action = "wait"
    bucket = "waiting"
    ask_user = False

    if status == "gone":
        bucket, action = "gone", "none"
    elif status == "reopened":
        bucket, action = "needs_you", "listing reappeared; review it and file again if it is still this person"
        ask_user = True
    elif status == "claimed_removed" or reply_class == "removed":
        bucket = "needs_you"
        action = "recheck the listing before marking it gone"
        due_on = row.get("recheck_due_on") or due_on
        basis = f"operational recheck window, {RECHECK_DAYS} calendar days. Not a statutory deadline."
        verified = False
        ask_user = True
    elif reply_class == "unknown":
        bucket, action, ask_user = "needs_you", "ask the user what this reply means", True
        due_on, basis, verified = None, "unverified: reply did not match a rule", False
    elif reply_class == "needs_id":
        bucket, action, ask_user = "needs_you", "do not request government ID; use a safer alternative", True
    elif reply_class == "verify_link":
        bucket, action, ask_user = "needs_you", "check the verify link, then open it only on the broker domain", True
    elif reply_class == "use_form":
        bucket, action, ask_user = "needs_you", "file the broker's own opt-out form", True
    elif reply_class == "needs_more_info":
        bucket, action, ask_user = "needs_you", "ask the person before sharing anything the form did not already require", True
    elif reply_class == "bounced":
        bucket, action, ask_user = "needs_you", "message bounced; ask which mailbox or form to use", True
    elif reply_class == "no_record":
        bucket, action, ask_user = "needs_you", "recheck the live listing; no-record is not gone", True
    elif reply_class == "refused":
        bucket, ask_user = "needs_you", True
        appeal_sent = row.get("appeal_sent_on")
        drafted = (row.get("draft_kind"), row.get("draft_status"))
        ok, why = False, ""
        if appeal_sent:
            reminder_on, reminder_basis = appeal_reminder(
                row.get("region") or "", received, date.fromisoformat(appeal_sent), attested,
            )
        else:
            ok, why = appeal_available(row.get("region") or "", received, today, attested)
        if appeal_sent and rung >= 3:
            bucket, ask_user = "waiting", False
            action = "regulator step recorded as sent; no further draft"
            due_on, basis, verified = None, "unverified: regulator step recorded as sent; no further clock", False
        elif appeal_sent and drafted == ("appeal", "sent"):
            # No reply since the appeal went out: wait until the reminder, then offer the regulator rung.
            due_on, basis, verified = reminder_on, reminder_basis, False
            if today > date.fromisoformat(reminder_on):
                bucket, draft_kind = "overdue", "regulator"
                action = f"appeal sent {appeal_sent} has no answer past its reminder; regulator draft awaiting approval"
            else:
                bucket, ask_user = "waiting", False
                action = "appeal marked sent; waiting on the controller"
        elif appeal_sent and drafted == ("regulator", "awaiting_approval"):
            draft_kind = "regulator"
            action = f"regulator draft awaiting approval after the appeal sent {appeal_sent}"
            due_on, basis, verified = reminder_on, reminder_basis, False
            if today > date.fromisoformat(reminder_on):
                bucket = "overdue"
        elif appeal_sent:
            # A refusal recorded after the appeal was sent answers the appeal: no second appeal.
            draft_kind = "regulator"
            action = f"appeal sent {appeal_sent} was refused; regulator draft awaiting approval"
            due_on, verified = None, False
            basis = (f"unverified: refused again after the appeal sent {appeal_sent}; "
                     "no further statutory clock is computed")
        elif ok:
            draft_kind = "appeal"
            action = "appeal draft awaiting approval"
        else:
            action = f"broker refused. {why}"
            basis = why if str(why).lower().startswith("unverified") else f"unverified: {why}"
            verified = False
    elif status == "needs_you" and reply_class in (None, "acknowledged"):
        bucket, action, ask_user = "needs_you", "listing still present on recheck", True
    elif reply_class in (None, "acknowledged") or status == "waiting":
        if rung >= 3:
            bucket = "waiting"
            action = "regulator step recorded as sent; no further draft"
            ask_user = False
        elif passed:
            bucket = "overdue"
            draft_kind = DRAFT_BY_RUNG[rung]
            action = f"{draft_kind.replace('_', ' ')} draft awaiting approval"
            ask_user = True
        elif not verified and reminder_passed and reply_class in (None, "acknowledged") and rung == 0:
            bucket = "needs_you"
            action = "statutory deadline unverified; ask the user before any follow-up. No draft was prepared."
            ask_user = True
            due_on = reminder
            basis = (basis or "unverified") + (
                f". Operational reminder {UNVERIFIED_REMINDER_DAYS} calendar days after receipt, not a statutory deadline."
            )
        else:
            bucket = "waiting"
            action = "wait for the broker" if reply_class == "acknowledged" else "wait for a reply"
            if not verified:
                due_on = reminder
                if basis and "Operational reminder" not in basis:
                    basis = basis + (
                        f". Operational reminder {UNVERIFIED_REMINDER_DAYS} calendar days after receipt, not a statutory deadline."
                    )
    else:
        bucket, action, ask_user = "needs_you", "ask the user what to do next", True

    public = {
        "case_id": row.get("case_id"),
        "broker": row.get("broker") or "Unknown broker",
        "bucket": bucket,
        "status": status,
        "reply_class": reply_class,
        "action": action,
        "due_on": due_on,
        "due_in": _due_in(due_on, today),
        "due_basis": basis,
        "due_verified": verified,
        "draft_kind": draft_kind,
        "draft_ready": bool(draft_kind),
        "ask_user": ask_user,
        "silence_rung": rung,
    }
    # Status shown for a removal claim stays claimed_removed even before the row is saved.
    if reply_class == "removed":
        public["status"] = "claimed_removed"
    return {
        "public": public,
        "deadline": deadline,
        "row": row,
        "draft_kind": draft_kind,
    }


def _person(con: Any, person_id: int) -> dict[str, Any]:
    row = con.execute("SELECT * FROM person WHERE id = ?", (person_id,)).fetchone()
    if row is None:
        raise ValueError(f"no person {person_id}")
    person = dict(row)
    if not person.get("active", 1):
        raise ValueError("person is inactive")
    if person.get("consent_basis") == "unconfirmed":
        raise ValueError("consent is unconfirmed")
    if not person.get("intake_complete", 0):
        raise ValueError("intake is incomplete")
    return person


def _attested_region(con: Any, person_id: int) -> str | None:
    row = con.execute(
        "SELECT region FROM residency_attestation WHERE person_id = ? AND revoked_at_utc IS NULL "
        "ORDER BY id DESC LIMIT 1",
        (person_id,),
    ).fetchone()
    return row[0] if row else None


def _inbox(con: Any, person_id: int) -> str | None:
    row = con.execute(
        "SELECT value FROM identifier WHERE person_id = ? AND kind = 'email' ORDER BY id LIMIT 1",
        (person_id,),
    ).fetchone()
    return row[0] if row else None


def _broker(con: Any, broker_id: int) -> dict[str, Any]:
    row = con.execute("SELECT * FROM broker WHERE id = ?", (broker_id,)).fetchone()
    if row is None:
        raise ValueError(f"no broker {broker_id}")
    return dict(row)


def _listing(con: Any, listing_id: int | None, person_id: int) -> dict[str, Any] | None:
    if not listing_id:
        return None
    row = con.execute("SELECT * FROM listing WHERE id = ?", (listing_id,)).fetchone()
    if row is None or int(row["person_id"]) != int(person_id):
        raise ValueError("listing is not on this person's ledger")
    return dict(row)


def _request(con: Any, request_id: int | None) -> dict[str, Any] | None:
    if not request_id:
        return None
    row = con.execute("SELECT * FROM privacy_request WHERE id = ?", (request_id,)).fetchone()
    if row is None:
        raise ValueError(f"no privacy request {request_id}")
    return dict(row)


def _context_from_case(con: Any, case: dict[str, Any]) -> dict[str, Any]:
    person = _person(con, int(case["person_id"]))
    broker = _broker(con, int(case["broker_id"]))
    listing = _listing(con, case.get("listing_id"), int(case["person_id"]))
    req = _request(con, case.get("privacy_request_id"))
    rights = ["delete", "opt_out"]
    if case.get("rights_json"):
        rights = json.loads(case["rights_json"])
    elif req and req.get("rights"):
        rights = json.loads(req["rights"])
    received = case.get("received_on") or (req.get("received_on") if req else None)
    return {
        "case_id": case["id"],
        "request_id": case.get("privacy_request_id"),
        "person_id": person["id"],
        "broker_id": broker["id"],
        "broker": broker["name"],
        "listing_id": listing["id"] if listing else None,
        "listing_url": listing["url"] if listing else None,
        "optout_url": broker.get("optout_url"),
        "name": person["legal_name"],
        "region": (req.get("region") if req else None) or person.get("residency_region") or "",
        "inbox": (req.get("inbox") if req else None) or _inbox(con, person["id"]),
        "reply_class": case.get("reply_class"),
        "status": case["status"],
        "silence_rung": case.get("silence_rung") or 0,
        "received_on": received,
        "wait_anchor": case.get("wait_anchor") or received,
        "wait_days": case.get("wait_days"),
        "wait_day_type": case.get("wait_day_type"),
        "wait_cite": case.get("wait_cite"),
        "recheck_due_on": case.get("recheck_due_on"),
        "draft_kind": case.get("draft_kind"),
        "draft_status": case.get("draft_status"),
        "draft_text": case.get("draft_text"),
        "appeal_sent_on": case.get("appeal_sent_on"),
        "universal": bool(req and req.get("universal")),
        "pack_id": req.get("pack_id") if req else None,
        "pack_version": req.get("pack_version") if req else None,
        "rights": rights,
        "extended": bool(req and req.get("extended_on")),
        "attested_region": _attested_region(con, person["id"]),
        "sender": (req.get("sender") if req else None) or "self",
    }


def _context_from_request(con: Any, req: dict[str, Any]) -> dict[str, Any]:
    person = dict(con.execute("SELECT * FROM person WHERE id = ?", (req["person_id"],)).fetchone())
    broker = _broker(con, int(req["broker_id"]))
    if not person.get("active", 1) or person.get("consent_basis") == "unconfirmed" or not person.get("intake_complete", 0):
        raise ValueError("skip")
    return {
        "case_id": None,
        "request_id": req["id"],
        "person_id": person["id"],
        "broker_id": broker["id"],
        "broker": broker["name"],
        "listing_id": None,
        "listing_url": None,
        "optout_url": broker.get("optout_url"),
        "name": person["legal_name"],
        "region": req.get("region") or "",
        "inbox": req.get("inbox") or _inbox(con, person["id"]),
        "reply_class": None,
        "status": "waiting",
        "silence_rung": 0,
        "received_on": req.get("received_on"),
        "wait_anchor": req.get("received_on"),
        "wait_days": None,
        "wait_day_type": None,
        "wait_cite": None,
        "recheck_due_on": None,
        "draft_kind": None,
        "draft_status": None,
        "draft_text": None,
        "universal": bool(req.get("universal")),
        "pack_id": req.get("pack_id"),
        "pack_version": req.get("pack_version"),
        "rights": json.loads(req["rights"]) if req.get("rights") else ["delete", "opt_out"],
        "extended": bool(req.get("extended_on")),
        "attested_region": _attested_region(con, person["id"]),
        "sender": req.get("sender") or "self",
    }


def _load_rows(con: Any, person_id: int | None) -> list[dict[str, Any]]:
    where = ""
    args: list[Any] = []
    if person_id is not None:
        where = "WHERE c.person_id = ?"
        args.append(person_id)
    cases = [dict(r) for r in con.execute(f"SELECT * FROM broker_case c {where} ORDER BY c.id", args)]
    rows = []
    linked = set()
    for case in cases:
        if case.get("privacy_request_id"):
            linked.add(int(case["privacy_request_id"]))
        try:
            rows.append(_context_from_case(con, case))
        except ValueError:
            continue
    req_sql = "SELECT * FROM privacy_request WHERE kind = 'request' AND closed_on IS NULL"
    req_args: list[Any] = []
    if person_id is not None:
        req_sql += " AND person_id = ?"
        req_args.append(person_id)
    if _table(con, "privacy_request"):
        for req in con.execute(req_sql, req_args):
            if int(req["id"]) in linked or not req["received_on"]:
                continue
            try:
                rows.append(_context_from_request(con, dict(req)))
            except ValueError:
                continue
    return rows


def _table(con: Any, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def build_queue(con: Any, *, today: date | None = None, person_id: int | None = None) -> dict[str, Any]:
    """Privacy-safe what's-next groups. Does not write and does not include draft text."""
    today = today or utcnow().date()
    groups = {key: [] for key in BUCKETS}
    if not _table(con, "broker_case"):
        return {"as_of": today.isoformat(), "counts": {k: 0 for k in BUCKETS}, "groups": groups, "items": []}
    items = []
    for row in _load_rows(con, person_id):
        public = plan_case(row, today)["public"]
        groups[public["bucket"]].append(public)
        items.append(public)
    for key in BUCKETS:
        groups[key].sort(key=lambda r: (r.get("due_on") or "9999", (r.get("broker") or "").lower(), r.get("case_id") or 0))
    return {
        "as_of": today.isoformat(),
        "counts": {key: len(groups[key]) for key in BUCKETS},
        "groups": groups,
        "items": items,
    }


def _log(con: Any, row: dict[str, Any], action: str, result: str, evidence: str | None, when: str) -> None:
    con.execute(
        "INSERT INTO action_log (person_id, listing_id, broker_id, actor, action, channel, "
        "request_id, result, evidence_path, listing_url, occurred_at_utc, occurred_at_local) "
        "VALUES (?, ?, ?, 'agent', ?, 'email', NULL, ?, ?, ?, ?, ?)",
        (row["person_id"], row.get("listing_id"), row["broker_id"], action, result,
         evidence, row.get("listing_url"), when, when),
    )


def _set_listing(con: Any, listing_id: int | None, status: str, when: str) -> None:
    if not listing_id:
        return
    con.execute(
        "UPDATE listing SET status = ?, updated_at_utc = ? WHERE id = ?",
        (status, when, listing_id),
    )


def _insert_clock(con: Any, row: dict[str, Any], kind: str, basis: str, start: str, due: str, notes: str) -> None:
    con.execute(
        "INSERT INTO clock (person_id, listing_id, broker_id, kind, legal_basis, started_at_utc, "
        "due_at_utc, status, notes) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?)",
        (row["person_id"], row.get("listing_id"), row["broker_id"], kind, basis,
         f"{start}T00:00:00Z", f"{due}T23:59:59Z", notes),
    )


def _save_evidence(workspace: Path, body: str, when: date) -> str:
    digest = sha256_text(body)[:12]
    folder = workspace / "evidence" / when.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, stat.S_IRWXU)
    path = folder / f"reply-{digest}.txt"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(body)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    return str(path)


def _insert_case(con: Any, fields: dict[str, Any], when: str) -> int:
    con.execute(
        "INSERT INTO broker_case (person_id, broker_id, listing_id, privacy_request_id, reply_class, "
        "status, silence_rung, received_on, wait_anchor, due_on, due_basis, due_verified, wait_days, "
        "wait_day_type, wait_cite, rights_json, recheck_due_on, draft_kind, draft_status, draft_text, "
        "draft_sha256, created_at_utc, updated_at_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (fields["person_id"], fields["broker_id"], fields.get("listing_id"), fields.get("privacy_request_id"),
         fields.get("reply_class"), fields.get("status") or "waiting", fields.get("silence_rung") or 0,
         fields.get("received_on"), fields.get("wait_anchor"), fields.get("due_on"), fields.get("due_basis"),
         1 if fields.get("due_verified") else 0, fields.get("wait_days"), fields.get("wait_day_type"),
         fields.get("wait_cite"),
         json.dumps(fields["rights"]) if isinstance(fields.get("rights"), list) else fields.get("rights"),
         fields.get("recheck_due_on"), fields.get("draft_kind"),
         fields.get("draft_status"), fields.get("draft_text"), fields.get("draft_sha256"), when, when),
    )
    return int(con.execute("SELECT last_insert_rowid()").fetchone()[0])


def _deadline_fields(row: dict[str, Any], today: date) -> dict[str, Any]:
    plan = plan_case(row, today)
    deadline = plan["deadline"]
    return {
        "due_on": deadline["due_on"] if int(row.get("silence_rung") or 0) == 0 else plan["public"]["due_on"],
        "due_basis": plan["public"]["due_basis"],
        "due_verified": 1 if plan["public"]["due_verified"] else 0,
        "wait_days": deadline.get("days"),
        "wait_day_type": deadline.get("day_type"),
        "wait_cite": deadline.get("cite"),
        "wait_anchor": row.get("wait_anchor") or row.get("received_on"),
    }


def open_filed(
    con: Any,
    *,
    person_id: int,
    broker_id: int,
    received_on: str,
    today: date | None = None,
    listing_id: int | None = None,
    request_id: int | None = None,
    rights: list[str] | None = None,
) -> dict[str, Any]:
    """Record that an opt-out or letter was sent and no reply has arrived."""
    today = today or utcnow().date()
    received = parse_day(received_on).isoformat()
    person = _person(con, person_id)
    broker = _broker(con, broker_id)
    listing = _listing(con, listing_id, person_id)
    req = _request(con, request_id)
    if req and int(req["person_id"]) != int(person_id):
        raise ValueError("privacy request is for a different person")
    if req and int(req["broker_id"]) != int(broker_id):
        raise ValueError("privacy request is for a different broker")
    existing = None
    if request_id:
        existing = con.execute(
            "SELECT * FROM broker_case WHERE privacy_request_id = ? AND status != 'gone' ORDER BY id DESC LIMIT 1",
            (request_id,),
        ).fetchone()
    if existing is None and listing_id:
        existing = con.execute(
            "SELECT * FROM broker_case WHERE person_id = ? AND broker_id = ? AND listing_id = ? "
            "AND status != 'gone' ORDER BY id DESC LIMIT 1",
            (person_id, broker_id, listing_id),
        ).fetchone()
    if existing is None and not listing_id:
        existing = con.execute(
            "SELECT * FROM broker_case WHERE person_id = ? AND broker_id = ? AND listing_id IS NULL "
            "AND status != 'gone' ORDER BY id DESC LIMIT 1",
            (person_id, broker_id),
        ).fetchone()
    when = utc_iso()
    base = {
        "person_id": person_id,
        "broker_id": broker_id,
        "broker": broker["name"],
        "listing_id": listing["id"] if listing else None,
        "listing_url": listing["url"] if listing else None,
        "optout_url": broker.get("optout_url"),
        "name": person["legal_name"],
        "region": (req.get("region") if req else None) or person.get("residency_region") or "",
        "inbox": _inbox(con, person_id),
        "reply_class": None,
        "status": "waiting",
        "silence_rung": 0,
        "received_on": received,
        "wait_anchor": received,
        "rights": rights or (json.loads(req["rights"]) if req and req.get("rights") else ["delete", "opt_out"]),
        "extended": bool(req and req.get("extended_on")),
        "universal": bool(req and req.get("universal")),
        "pack_id": req.get("pack_id") if req else None,
        "pack_version": req.get("pack_version") if req else None,
        "attested_region": _attested_region(con, person_id),
        "recheck_due_on": None,
        "sender": "self",
    }
    fields = _deadline_fields(base, today)
    base.update(fields)
    if existing:
        case_id = int(existing["id"])
        # A new filing starts the case over: clear the old reply, rung, recheck date and drafts,
        # and replace the legal response clock with one counted from this receipt date.
        con.execute(
            "UPDATE broker_case SET received_on = ?, wait_anchor = ?, due_on = ?, due_basis = ?, "
            "due_verified = ?, wait_days = ?, wait_day_type = ?, wait_cite = ?, listing_id = COALESCE(listing_id, ?), "
            "privacy_request_id = COALESCE(privacy_request_id, ?), status = 'waiting', reply_class = NULL, "
            "silence_rung = 0, recheck_due_on = NULL, draft_kind = NULL, draft_status = NULL, "
            "draft_text = NULL, draft_sha256 = NULL, appeal_sent_on = NULL, updated_at_utc = ? WHERE id = ?",
            (received, received, fields["due_on"], fields["due_basis"], fields["due_verified"],
             fields["wait_days"], fields["wait_day_type"], fields["wait_cite"],
             base["listing_id"], request_id, when, case_id),
        )
        # Close the old case's response and escalation clocks. A privacy request's own statutory
        # clocks belong to the request (law-event closes them), so they stay open.
        con.execute(
            "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? AND listing_id IS ? "
            "AND kind IN ('legal_response', 'site_window') AND status IN ('open', 'overdue') "
            "AND id NOT IN (SELECT clock_id FROM privacy_request_clock)",
            (person_id, broker_id, existing["listing_id"] or base["listing_id"]),
        )
        if fields["due_on"] and fields["due_verified"]:
            _insert_clock(con, {**base, "listing_id": existing["listing_id"] or base["listing_id"]},
                          "legal_response", fields["due_basis"], received, fields["due_on"],
                          "Opened from a re-filed opt-out. " + fields["due_basis"])
    else:
        case_id = _insert_case(con, {
            "person_id": person_id, "broker_id": broker_id, "listing_id": base["listing_id"],
            "privacy_request_id": request_id, "reply_class": None, "status": "waiting",
            "silence_rung": 0, "received_on": received, "wait_anchor": received,
            "due_on": fields["due_on"], "due_basis": fields["due_basis"],
            "due_verified": fields["due_verified"], "wait_days": fields["wait_days"],
            "wait_day_type": fields["wait_day_type"], "wait_cite": fields["wait_cite"],
            "rights": base["rights"],
        }, when)
        if fields["due_on"] and fields["due_verified"]:
            _insert_clock(con, base, "legal_response", fields["due_basis"], received, fields["due_on"],
                          "Opened from a filed opt-out. " + fields["due_basis"])
    base["case_id"] = case_id
    _log(con, base, "file_opt_out", "waiting", None, when)
    public = plan_case(base, today)["public"]
    public["case_id"] = case_id
    return {
        "case_id": case_id,
        "reply_class": None,
        "status": "waiting",
        "matched_phrases": [],
        "explanation": "Filed. No reply recorded yet.",
        "guidance": ["Nothing was sent by this command. The filing was recorded as already sent by the person."],
        "next": public,
        "ask_user": public["ask_user"],
    }


def _find_open_case(con: Any, *, case_id: int | None, person_id: int, broker_id: int,
                    listing_id: int | None, request_id: int | None) -> dict[str, Any] | None:
    if case_id:
        row = con.execute("SELECT * FROM broker_case WHERE id = ?", (case_id,)).fetchone()
        if row is None:
            raise ValueError(f"no case {case_id}")
        if int(row["person_id"]) != int(person_id) and person_id:
            raise ValueError("case belongs to a different person")
        if row["status"] == "gone":
            raise ValueError(f"case {case_id} is already gone; file again to open a new case")
        return dict(row)
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM broker_case WHERE person_id = ? AND broker_id = ? AND status != 'gone' "
        "ORDER BY id DESC",
        (person_id, broker_id),
    )]
    if request_id:
        linked = [r for r in rows if r.get("privacy_request_id") and int(r["privacy_request_id"]) == int(request_id)]
        if linked:
            rows = linked
        else:
            rows = [r for r in rows if not r.get("privacy_request_id")]
    if not rows:
        return None
    if listing_id:
        exact = [r for r in rows if r.get("listing_id") and int(r["listing_id"]) == int(listing_id)]
        if exact:
            return exact[0]
        # Only a lone case with no listing yet can take a reply about a listing it never named.
        if len(rows) == 1 and not rows[0].get("listing_id"):
            return rows[0]
        return None
    if len(rows) == 1:
        return rows[0]
    bare = [r for r in rows if not r.get("listing_id")]
    if len(bare) == 1:
        return bare[0]
    raise ValueError(
        "this broker has several open cases; pass --listing-id or --case-id so the reply lands on the right one"
    )


def record_reply(
    con: Any,
    *,
    workspace: Path,
    person_id: int,
    broker_id: int,
    text: str,
    today: date | None = None,
    received_on: str | None = None,
    listing_id: int | None = None,
    request_id: int | None = None,
    case_id: int | None = None,
    from_domain: str = "",
) -> dict[str, Any]:
    if not (text or "").strip():
        raise ValueError("reply text is empty")
    today = today or utcnow().date()
    person = _person(con, person_id)
    broker = _broker(con, broker_id)
    listing = _listing(con, listing_id, person_id)
    req = _request(con, request_id)
    result = classify(text)
    status = status_for(result)
    links = check_links(text, [broker.get("optout_url") or "", (listing or {}).get("url") or ""])
    guide = guidance_for(result, links if result["reply_class"] in ("verify_link", "removed", "use_form") or any(
        row["reply_class"] == "verify_link" for row in result["also_matched"]
    ) else [])
    when = f"{today.isoformat()}T12:00:00Z"
    evidence = _save_evidence(workspace, text, today)
    existing = _find_open_case(
        con, case_id=case_id, person_id=person_id, broker_id=broker_id,
        listing_id=listing_id, request_id=request_id,
    )
    if req is None and existing and existing.get("privacy_request_id"):
        req = _request(con, int(existing["privacy_request_id"]))
    received = received_on or (existing.get("received_on") if existing else None) or (req.get("received_on") if req else None)
    # A late acknowledgement or an unreadable reply must not undo a removal claim, a reopen,
    # or a refusal whose appeal the person already sent.
    keep_state = bool(
        existing and result["reply_class"] in ("acknowledged", "unknown")
        and (existing["status"] in ("claimed_removed", "reopened")
             or (existing.get("appeal_sent_on") and existing["reply_class"] == "refused"))
    )
    if keep_state:
        status = existing["status"]
    if received:
        received = parse_day(received).isoformat()
    recheck_due = None
    if status == "claimed_removed":
        recheck_due = (today + timedelta(days=RECHECK_DAYS)).isoformat()
        if keep_state:
            recheck_due = existing.get("recheck_due_on") or recheck_due
    ctx = {
        "person_id": person_id,
        "broker_id": broker_id,
        "broker": broker["name"],
        "listing_id": (listing or {}).get("id") or (existing.get("listing_id") if existing else None),
        "listing_url": (listing or {}).get("url"),
        "optout_url": broker.get("optout_url"),
        "name": person["legal_name"],
        "region": (req.get("region") if req else None) or person.get("residency_region") or "",
        "inbox": _inbox(con, person_id),
        "reply_class": existing["reply_class"] if keep_state else result["reply_class"],
        "status": status,
        "silence_rung": int(existing["silence_rung"]) if existing else 0,
        "received_on": received,
        "wait_anchor": (existing.get("wait_anchor") if existing else None) or received,
        "rights": (
            json.loads(req["rights"]) if req and req.get("rights")
            else json.loads(existing["rights_json"]) if existing and existing.get("rights_json")
            else ["delete", "opt_out"]
        ),
        "extended": bool(req and req.get("extended_on")),
        "universal": bool(req and req.get("universal")),
        "pack_id": req.get("pack_id") if req else None,
        "pack_version": req.get("pack_version") if req else None,
        "attested_region": _attested_region(con, person_id),
        "recheck_due_on": recheck_due,
        "sender": (req.get("sender") if req else None) or "self",
        "wait_days": existing.get("wait_days") if existing else None,
        "wait_day_type": existing.get("wait_day_type") if existing else None,
        "wait_cite": existing.get("wait_cite") if existing else None,
        "appeal_sent_on": existing.get("appeal_sent_on") if existing else None,
        # A kept state keeps its draft; any other reply drops it (see the UPDATE below).
        "draft_kind": existing.get("draft_kind") if keep_state else None,
        "draft_status": existing.get("draft_status") if keep_state else None,
    }
    fields = _deadline_fields(ctx, today)
    # Keep the recheck date as the visible due date for a removal claim.
    if status == "claimed_removed":
        fields = dict(fields)
        fields["due_on"] = recheck_due
        fields["due_basis"] = f"operational recheck window, {RECHECK_DAYS} calendar days. Not a statutory deadline."
        fields["due_verified"] = 0
    if existing:
        case_pk = int(existing["id"])
        if keep_state:
            # Keep the claim and its recheck date; the reply is still stored below.
            con.execute("UPDATE broker_case SET updated_at_utc = ? WHERE id = ?", (when, case_pk))
        else:
            # A new classified reply is new information: any draft written for the old state is dropped.
            con.execute(
                "UPDATE broker_case SET reply_class = ?, status = ?, received_on = COALESCE(?, received_on), "
                "listing_id = COALESCE(listing_id, ?), privacy_request_id = COALESCE(privacy_request_id, ?), "
                "recheck_due_on = COALESCE(?, recheck_due_on), due_on = ?, due_basis = ?, due_verified = ?, "
                "wait_days = COALESCE(wait_days, ?), wait_day_type = COALESCE(wait_day_type, ?), "
                "wait_cite = COALESCE(wait_cite, ?), wait_anchor = COALESCE(wait_anchor, ?), "
                "draft_kind = NULL, draft_status = NULL, draft_text = NULL, draft_sha256 = NULL, "
                "updated_at_utc = ? WHERE id = ?",
                (result["reply_class"], status, received, ctx["listing_id"], request_id, recheck_due,
                 fields["due_on"], fields["due_basis"], fields["due_verified"], fields["wait_days"],
                 fields["wait_day_type"], fields["wait_cite"], received, when, case_pk),
            )
    else:
        case_pk = _insert_case(con, {
            "person_id": person_id, "broker_id": broker_id, "listing_id": ctx["listing_id"],
            "privacy_request_id": request_id, "reply_class": result["reply_class"], "status": status,
            "silence_rung": 0, "received_on": received, "wait_anchor": received,
            "due_on": fields["due_on"], "due_basis": fields["due_basis"],
            "due_verified": fields["due_verified"], "wait_days": fields["wait_days"],
            "wait_day_type": fields["wait_day_type"], "wait_cite": fields["wait_cite"],
            "recheck_due_on": recheck_due, "rights": ctx["rights"],
        }, when)
    con.execute(
        "INSERT INTO broker_reply (case_id, reply_class, matched_json, also_json, evidence_sha256, "
        "evidence_path, from_domain, received_at_utc, explanation) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (case_pk, result["reply_class"], json.dumps(result["matched_phrases"]),
         json.dumps(result["also_matched"]), sha256_text(text), evidence, from_domain or None,
         when, result["explanation"]),
    )
    ctx["case_id"] = case_pk
    ctx["listing_url"] = (listing or {}).get("url")
    _log(con, ctx, "classify_reply", result["reply_class"], evidence, when)
    # Never flip the public listing to gone from a reply.
    public = plan_case({**ctx, "status": status, "recheck_due_on": recheck_due,
                        "wait_days": fields["wait_days"], "wait_day_type": fields["wait_day_type"],
                        "wait_cite": fields["wait_cite"]}, today)["public"]
    public["case_id"] = case_pk
    return {
        "case_id": case_pk,
        "reply_class": result["reply_class"],
        "status": status,
        "matched_phrases": result["matched_phrases"],
        "also_matched": result["also_matched"],
        "explanation": result["explanation"],
        "guidance": guide,
        "links": links,
        "evidence_path": evidence,
        "next": public,
        "ask_user": result["reply_class"] == "unknown" or public["ask_user"],
    }


def recheck(
    con: Any,
    *,
    case_id: int,
    outcome: str,
    today: date | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Record a fresh search or URL check. ``missing`` is the only path to gone."""
    if outcome not in ("missing", "present"):
        raise ValueError("outcome must be missing or present")
    today = today or utcnow().date()
    case = con.execute("SELECT * FROM broker_case WHERE id = ?", (case_id,)).fetchone()
    if case is None:
        raise ValueError(f"no case {case_id}")
    case = dict(case)
    person = _person(con, int(case["person_id"]))
    when = f"{today.isoformat()}T12:00:00Z"
    ctx = _context_from_case(con, case)
    previous = case["status"]
    if outcome == "missing":
        new_status = "gone"
        _set_listing(con, case.get("listing_id"), "gone", when)
        con.execute(
            "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? AND listing_id IS ? "
            "AND status IN ('open', 'overdue') AND kind != 'relist_90d'",
            (case["person_id"], case["broker_id"], case.get("listing_id")),
        )
        watching = con.execute(
            "SELECT 1 FROM clock WHERE person_id = ? AND broker_id = ? AND listing_id IS ? "
            "AND kind = 'relist_90d' AND status IN ('open', 'overdue')",
            (case["person_id"], case["broker_id"], case.get("listing_id")),
        ).fetchone()
        if previous == "gone" and watching:
            pass  # a repeat check of a listing already confirmed gone keeps its one watch
        else:
            con.execute(
                "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? AND listing_id IS ? "
                "AND kind = 'relist_90d' AND status IN ('open', 'overdue')",
                (case["person_id"], case["broker_id"], case.get("listing_id")),
            )
            due = (today + timedelta(days=RELIST_DAYS)).isoformat()
            _insert_clock(
                con, ctx, "relist_90d", "playbook re-list watch", today.isoformat(), due,
                "Playbook re-list watch, 90 calendar days. Not a statutory deadline.",
            )
        if case.get("listing_id"):
            con.execute(
                "UPDATE leftover SET open = 0, updated_at_utc = ? WHERE listing_id = ? AND open = 1",
                (when, case["listing_id"]),
            )
        action = "confirmed gone by recheck"
    else:
        if previous in ("gone", "claimed_removed"):
            new_status = "reopened"
            action = "reopened because the listing is present again"
        else:
            new_status = "needs_you" if previous != "waiting" else previous
            if previous == "waiting":
                new_status = "needs_you"
            action = "listing still present"
        if case.get("listing_id"):
            _set_listing(con, case["listing_id"], "leftover", when)
            open_left = con.execute(
                "SELECT id FROM leftover WHERE listing_id = ? AND open = 1", (case["listing_id"],)
            ).fetchone()
            if open_left is None:
                con.execute(
                    "INSERT INTO leftover (listing_id, why, next_step, open, updated_at_utc) "
                    "VALUES (?, ?, ?, 1, ?)",
                    (case["listing_id"], "listing still present on recheck",
                     "review and file again if it is still this person", when),
                )
    con.execute(
        "UPDATE broker_case SET status = ?, updated_at_utc = ?, draft_kind = NULL, "
        "draft_status = NULL, draft_text = NULL, draft_sha256 = NULL WHERE id = ?",
        (new_status, when, case_id),
    )
    _log(con, ctx, "recheck", f"{outcome}:{new_status}", None, when)
    ctx["status"] = new_status
    ctx["reply_class"] = case.get("reply_class")
    public = plan_case(ctx, today)["public"]
    public["case_id"] = case_id
    public["status"] = new_status
    return {
        "case_id": case_id,
        "outcome": outcome,
        "previous_status": previous,
        "status": new_status,
        "action": action,
        "note": note,
        "person": person["legal_name"],
        "next": public,
        "listing_status": _listing_status(con, case.get("listing_id")),
    }


def _listing_status(con: Any, listing_id: int | None) -> str | None:
    if not listing_id:
        return None
    row = con.execute("SELECT status FROM listing WHERE id = ?", (listing_id,)).fetchone()
    return row[0] if row else None


def _render_file(name: str, mapping: dict[str, str]) -> str:
    body = (TEMPLATES / name).read_text(encoding="utf-8")
    text = Template(body).safe_substitute(mapping)
    return strip_dashes(text).strip() + "\n"


def render_draft(kind: str, row: dict[str, Any], basis: str, today: date | None = None) -> str:
    listing = row.get("listing_url") or "the listing recorded in the local ledger"
    received = row.get("received_on") or "the date recorded in the local ledger"
    mapping = {
        "broker": row.get("broker") or "the broker",
        "name": row.get("name") or "the person",
        "received_on": received,
        "basis": basis or "deadline unverified",
        "listing": listing,
    }
    if kind == "follow_up":
        body = _render_file("follow-up.md", mapping)
    elif kind == "final_notice":
        body = _render_file("final-notice.md", mapping)
    elif kind == "regulator":
        body = _render_regulator(mapping)
    elif kind == "appeal":
        body = _render_appeal(row, basis, today or utcnow().date())
    else:
        raise ValueError(f"unknown draft {kind}")
    if NOT_LEGAL not in body:
        body = NOT_LEGAL + "\n\n" + body
    return body if body.endswith("\n") else body + "\n"


def _render_regulator(mapping: dict[str, str]) -> str:
    source = (TEMPLATES / "regulator-complaint.md").read_text(encoding="utf-8")
    # Keep the letter, drop the playbook commentary above the subject line.
    idx = source.find("Subject:")
    letter = source[idx:] if idx >= 0 else source
    letter = letter.replace("```text", "").replace("```", "")
    letter = re.sub(r"\[phone last 4 / street[^\]]*\]", "only what the listing already shows", letter)
    replacements = {
        "[broker]": mapping["broker"],
        "[listing URL]": mapping["listing"],
        "[exactly as shown]": mapping["name"],
        "[url]": mapping["listing"],
        "[city, region]": "as shown on the listing",
        "[phone last 4 / street, only if shown]": "only what the listing already shows",
        "[date, request id, mailbox used]": mapping["received_on"],
        "[date, or \"broker never sent a link\"]": "see the local ledger",
        "[date, destination, message-id]": "see the local ledger",
        "[date, what is still shown]": "recheck still shows the listing",
        "[state]": "the person's state of residence",
        "[name as listed]": mapping["name"],
        "[state AG consumer-privacy unit / DPA / attorney]": "the regulator or attorney the person chooses",
    }
    for old, new in replacements.items():
        letter = letter.replace(old, new)
    letter = strip_dashes(letter).strip()
    note = (
        f"{NOT_LEGAL}\n\n"
        "Do not send this unless the person approves it. "
        f"Basis: {mapping['basis']}\n\n"
    )
    return note + letter + "\n"


def _render_appeal(row: dict[str, Any], basis: str, today: date) -> str:
    laws = _laws()
    if not row.get("received_on"):
        raise ValueError("record the receipt date before drafting an appeal")
    packs = laws.load_packs()
    attested = bool(row.get("attested_region") and row["attested_region"] == (row.get("region") or ""))
    sel = laws.select_pack(
        packs, row.get("region") or "", on=date.fromisoformat(row["received_on"]),
        today=today, attested=attested,
    )
    if sel.universal or not sel.pack["clocks"]["appeal"].get("available"):
        raise ValueError("no statutory appeal in the selected pack")
    _tid, text = laws.render_appeal(
        sel.pack, sel.region, controller=row.get("broker") or "the broker",
        name=row.get("name") or "the person", received_on=row["received_on"],
        sender=row.get("sender") or "self", reply_to=row.get("inbox"),
    )
    header = f"{NOT_LEGAL}\n\nDo not send this unless the person approves it. Basis: {basis}\n\n"
    return header + strip_dashes(text)


def _materialize(con: Any, row: dict[str, Any], today: date, when: str) -> dict[str, Any]:
    if row.get("case_id"):
        return row
    deadline = statutory_deadline(
        region=row.get("region") or "",
        received_on=date.fromisoformat(row["received_on"]) if row.get("received_on") else None,
        today=today,
        attested=bool(row.get("attested_region") and row.get("attested_region") == row.get("region")),
        rights=list(row.get("rights") or []),
        extended=bool(row.get("extended")),
        universal=bool(row.get("universal")),
        pack_id=row.get("pack_id"),
        pack_version=row.get("pack_version"),
    )
    case_id = _insert_case(con, {
        "person_id": row["person_id"], "broker_id": row["broker_id"],
        "listing_id": row.get("listing_id"), "privacy_request_id": row.get("request_id"),
        "reply_class": row.get("reply_class"), "status": row.get("status") or "waiting",
        "silence_rung": row.get("silence_rung") or 0, "received_on": row.get("received_on"),
        "wait_anchor": row.get("received_on"), "due_on": deadline["due_on"],
        "due_basis": deadline["basis"], "due_verified": 1 if deadline["verified"] else 0,
        "wait_days": deadline.get("days"), "wait_day_type": deadline.get("day_type"),
        "wait_cite": deadline.get("cite"), "rights": list(row.get("rights") or []),
    }, when)
    row = dict(row)
    row["case_id"] = case_id
    row["wait_days"] = deadline.get("days")
    row["wait_day_type"] = deadline.get("day_type")
    row["wait_cite"] = deadline.get("cite")
    row["wait_anchor"] = row.get("received_on")
    return row


def prepare_next(con: Any, *, today: date | None = None, person_id: int | None = None) -> dict[str, Any]:
    """Compute the queue, store any draft as awaiting approval, and do not send it."""
    today = today or utcnow().date()
    when = f"{today.isoformat()}T12:00:00Z"
    if not _table(con, "broker_case"):
        raise ValueError("ledger has no broker_case table; run init or a write command so the schema migrates")
    prepared = []
    for row in _load_rows(con, person_id):
        plan = plan_case(row, today)
        kind = plan["draft_kind"]
        if kind:
            row = _materialize(con, row, today, when)
            case_id = int(row["case_id"])
            current = con.execute(
                "SELECT draft_kind, draft_status, draft_text FROM broker_case WHERE id = ?",
                (case_id,),
            ).fetchone()
            if current and current["draft_status"] == "awaiting_approval" and current["draft_kind"] == kind and current["draft_text"]:
                text = current["draft_text"]
            else:
                text = render_draft(kind, row, plan["public"]["due_basis"] or "", today)
                con.execute(
                    "UPDATE broker_case SET draft_kind = ?, draft_status = 'awaiting_approval', "
                    "draft_text = ?, draft_sha256 = ?, updated_at_utc = ? WHERE id = ?",
                    (kind, text, sha256_text(text), when, case_id),
                )
                _log(con, row, "draft_prepared", kind, None, when)
            plan["public"]["draft_text"] = text
            plan["public"]["draft_status"] = "awaiting_approval"
        plan["public"]["case_id"] = row.get("case_id")
        prepared.append(plan["public"])
    groups = {key: [] for key in BUCKETS}
    for item in prepared:
        groups[item["bucket"]].append(item)
    for key in BUCKETS:
        groups[key].sort(key=lambda r: (r.get("due_on") or "9999", (r.get("broker") or "").lower(), r.get("case_id") or 0))
    return {
        "as_of": today.isoformat(),
        "counts": {key: len(groups[key]) for key in BUCKETS},
        "groups": groups,
        "items": prepared,
        "sent": False,
        "note": "Nothing was sent. Drafts are awaiting the person's approval.",
    }


def mark_sent(con: Any, *, case_id: int, today: date | None = None, step: str | None = None) -> dict[str, Any]:
    """Record that the person sent the current draft. This program does not send it."""
    today = today or utcnow().date()
    case = con.execute("SELECT * FROM broker_case WHERE id = ?", (case_id,)).fetchone()
    if case is None:
        raise ValueError(f"no case {case_id}")
    case = dict(case)
    if case.get("draft_status") != "awaiting_approval" or not case.get("draft_kind"):
        raise ValueError("no draft is awaiting approval on this case")
    if step and step != case["draft_kind"]:
        raise ValueError(f"awaiting {case['draft_kind']}, not {step}")
    _person(con, int(case["person_id"]))
    kind = case["draft_kind"]
    when = f"{today.isoformat()}T12:00:00Z"
    ctx = _context_from_case(con, case)
    rung = int(case.get("silence_rung") or 0)
    if kind == "regulator":
        # The regulator is the last rung, whether it follows silence or a refused appeal.
        rung = 3
    elif kind in ("follow_up", "final_notice"):
        rung = min(3, rung + 1)
    anchor = today.isoformat()
    due_on = None
    basis = case.get("due_basis") or ""
    verified = 0
    if kind != "appeal" and case.get("wait_days") and case.get("wait_day_type") and rung < 3:
        due_on = escalation_due(today, int(case["wait_days"]), case["wait_day_type"]).isoformat()
        basis = (
            f"operational escalation, {case['wait_days']} {case['wait_day_type']} days from {anchor} "
            f"using the pack response length"
            + (f" ({case['wait_cite']})" if case.get("wait_cite") else "")
            + ". Whether the statute requires another period is unverified."
        )
        _insert_clock(con, ctx, "site_window", basis, anchor, due_on,
                      "Escalation wait after the person sent a draft. Not an extra statutory period.")
    elif kind == "appeal":
        received = ctx.get("received_on")
        due_on, basis = appeal_reminder(
            ctx.get("region") or "", date.fromisoformat(received) if received else None, today,
            bool(ctx.get("attested_region") and ctx["attested_region"] == ctx.get("region")),
        )
    con.execute(
        "UPDATE broker_case SET draft_status = 'sent', silence_rung = ?, wait_anchor = ?, "
        "due_on = ?, due_basis = ?, due_verified = ?, updated_at_utc = ?, "
        "appeal_sent_on = CASE WHEN ? = 'appeal' THEN ? ELSE appeal_sent_on END WHERE id = ?",
        (rung, anchor, due_on, basis, verified, when, kind, anchor, case_id),
    )
    _log(con, ctx, "mark_sent", kind, None, when)
    return {
        "case_id": case_id,
        "step": kind,
        "status": "sent",
        "silence_rung": rung,
        "due_on": due_on,
        "due_basis": basis,
        "sent_by_program": False,
        "note": "Recorded as sent by the person. This program did not send the message.",
    }


def format_reply(out: dict[str, Any]) -> str:
    lines = [
        f"case {out['case_id']}: {out.get('reply_class') or 'filed'} -> {out.get('status')}",
        f"explanation: {out.get('explanation', '')}",
    ]
    if out.get("matched_phrases"):
        lines.append("matched: " + "; ".join(out["matched_phrases"]))
    for row in out.get("also_matched") or []:
        lines.append(f"also matched: {row['reply_class']} ({row['phrase']})")
    nxt = out.get("next") or {}
    if nxt:
        lines.append(
            f"next: {BUCKET_LABEL.get(nxt['bucket'], nxt['bucket'])}: {nxt['action']}"
            + (f" due {nxt['due_on']} ({nxt['due_in']})" if nxt.get("due_on") else "")
        )
        if nxt.get("due_basis"):
            lines.append(f"basis: {nxt['due_basis']}")
    for line in out.get("guidance") or []:
        lines.append(f"guidance: {line}")
    if out.get("ask_user"):
        lines.append("Ask the user before treating this as resolved.")
    lines.append("Nothing was sent.")
    return "\n".join(lines) + "\n"


def format_queue(queue: dict[str, Any]) -> str:
    lines = [
        f"What's next (as of {queue['as_of']})",
        queue.get("note") or "Nothing was sent. Drafts wait for the person's approval.",
    ]
    counts = queue["counts"]
    lines.append(
        f"{counts['needs_you']} need you, {counts['waiting']} waiting on a broker, "
        f"{counts['overdue']} overdue, {counts['gone']} confirmed gone."
    )
    for key in BUCKETS:
        rows = queue["groups"][key]
        lines.append(f"{BUCKET_LABEL[key]} ({len(rows)})")
        if not rows:
            lines.append("  (none)")
            continue
        for row in rows:
            ident = f"case {row['case_id']}" if row.get("case_id") else "case (not saved yet)"
            due = f", due {row['due_on']} ({row['due_in']})" if row.get("due_on") else ""
            verified = ""
            if row.get("due_basis"):
                verified = ", verified" if row.get("due_verified") else ", unverified"
            lines.append(f"  {ident} {row['broker']}: {row['action']}{due}{verified}")
            if row.get("due_basis"):
                lines.append(f"    basis: {row['due_basis']}")
            if row.get("draft_text"):
                lines.append("    draft awaiting approval:")
                for draft_line in row["draft_text"].rstrip().splitlines():
                    lines.append(f"    {draft_line}")
    lines.append("Notify the user only for Needs you and Overdue.")
    lines.append("Record a send with mark-sent. This command does not send mail.")
    return "\n".join(lines) + "\n"


def public_queue(queue: dict[str, Any]) -> dict[str, Any]:
    """Drop draft bodies before a chat card or recap sees the queue."""
    def scrub(item: dict[str, Any]) -> dict[str, Any]:
        keep = {k: v for k, v in item.items() if k not in ("draft_text", "draft_status")}
        return keep
    groups = {key: [scrub(row) for row in queue["groups"][key]] for key in BUCKETS if key in queue["groups"]}
    return {
        "as_of": queue.get("as_of"),
        "counts": queue.get("counts") or {k: 0 for k in BUCKETS},
        "groups": groups,
        "items": [scrub(row) for row in queue.get("items") or []],
    }
