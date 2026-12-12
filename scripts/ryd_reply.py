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

from bisect import bisect_left, bisect_right
import email
import email.errors
import email.utils
import hashlib
import html
import ipaddress
import json
import os
import re
import stat
import sys
import unicodedata
import zoneinfo
from datetime import date, datetime, timedelta, timezone
from email import policy
from functools import lru_cache
from pathlib import Path
from string import Template
from typing import Any
from urllib.parse import quote, urlparse

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "templates"
NOT_LEGAL = "This is not legal advice."
# Consented bases; mirrors ryd.CONSENT_OK (a test keeps them in sync). Anything
# else, including blanks and stray casing, fails closed.
CONSENT_OK = ("self", "parent_of_minor", "authorized_agent")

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

# A bare mention of a form ("we received your online form submission") is not a request to use one,
# so a form phrase needs a verb that asks the person to use it.
_FORM_ASKS = ("please visit", "please go to", "please use", "please submit", "please complete", "please fill out", "you must use", "kindly use")
_FORM_DETS = ("our", "the", "this")
_FORM_NOUNS = (
    "opt-out form", "opt out form", "online opt-out form", "online opt out form",
    "online form", "web form", "privacy request form",
    "suppression form", "form",
)
# The form nouns master matched on their own still count as an ask ("please complete our online
# opt-out form", "requests must be submitted through our web form"), unless the sentence
# acknowledges a form already sent (see _FORM_ACK).
_FORM_BARE = (
    "opt-out form", "opt out form", "please use our form", "use the form", "online form",
    "privacy request form", "submit the form", "web form", "suppression form",
)
_FORM_PHRASES = tuple(dict.fromkeys(_FORM_BARE + tuple(
    f"{ask} {det} {noun}" for ask in _FORM_ASKS for det in _FORM_DETS for noun in _FORM_NOUNS
)))

# "Your <thing> was/is/has been removed/deleted" is a removal claim only in a sentence with no
# condition, promise or limit in it (see _REMOVAL_CONDITION). Bare "is removed"/"is deleted" are
# not phrases: "data that is deleted cannot be recovered" is boilerplate, not a claim.
_REMOVAL_SUBJECTS = ("listing", "profile", "record", "information", "data", "page")
_REMOVAL_CLAIMS = tuple(
    f"your {noun} {verb} {done}"
    for noun in _REMOVAL_SUBJECTS for verb in ("was", "is", "has been") for done in ("removed", "deleted")
)
_CONDITIONAL_REMOVAL = frozenset(_REMOVAL_CLAIMS + ("was removed", "was deleted"))

# First matching class wins. Phrases are lowercase and match whole words only.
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
        "recipient rejected",
        "no such user",
        "message was not delivered",
        "returned to sender",
        "this is a permanent error",
        "could not be delivered",
        "user unknown",
        "address does not exist",
        "account does not exist",
        "mailbox does not exist",
        "user does not exist",
        "recipient does not exist",
        "email does not exist",
        "domain does not exist",
        "550 5.1.1",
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
        "photo identification",
        "proof of residency",
        "proof of address",
        "valid id",
        "identity document",
        "utility bill",
        "copy of your id",
        "upload a copy of your id",
        "identification document",
        "state-issued id",
        "verify your identity by uploading",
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
        "does not exist in our",
        "profile does not exist",
        "listing does not exist",
        "record does not exist",
    )),
    ("refused", (
        "request is denied",
        "request has been denied",
        "we deny your",
        "will not delete",
        "cannot comply",
        "unable to comply",
        "unable to fulfill",
        "cannot fulfill",
        "not required to delete",
        "we must decline",
        "request has been rejected",
        "we are refusing",
        "legal basis for denial",
        "we are unable to delete",
        "cannot delete",
        "unable to delete",
        "unable to remove",
        "not able to remove",
        "not able to delete",
        "will not remove",
        "cannot remove",
        "can't remove",
        "could not remove",
    )),
    ("removed", (
        "has been removed",
        "have been removed",
        "successfully removed",
        "we have removed",
        "we removed your",
        "we've removed",
        "has been deleted",
        "we have deleted",
        "we've deleted",
        "successfully deleted",
        "opt-out is complete",
        "opt out is complete",
        "suppression is complete",
        "deletion is complete",
        "removal is complete",
        "have suppressed your",
        "has been suppressed",
        "opted you out",
        "profile has been removed",
        "information has been deleted",
        "request has been completed",
        "erasure is complete",
        "was removed",
        "was deleted",
        *_REMOVAL_CLAIMS,
        "have taken down",
        "has been taken down",
        "have been taken down",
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
    ("use_form", _FORM_PHRASES),
    ("needs_more_info", (
        "we need more information",
        "we need additional information",
        "we need more details",
        "we need some more information",
        "need more information from you",
        "more information is required",
        "more information is needed",
        "additional information is required",
        "additional information is needed",
        "please provide",
        "please reply with",
        "insufficient information",
        "please clarify",
        "send more details",
        "send us more",
        "send more information",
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
    "hasn't been removed",
    "hasn't been deleted",
    "haven't removed",
    "haven't deleted",
    "won't be removed",
    "won't be deleted",
    "didn't remove",
    "didn't delete",
    "isn't removed",
    "isn't deleted",
    "aren't removed",
    "aren't deleted",
    "cannot confirm",
    "can't confirm",
    "unable to confirm",
    "do not assume",
    "don't assume",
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
    "Safer alternatives: answer with only the name, city, and listing URL already on the public page, try the broker's online opt-out form if you have not yet, or email their privacy contact without ID.",
    "If a form demands an identity document or a payment card, stop and let the person decide (skipping that broker is always okay). The agent does not collect or send either one.",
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
REGULATOR_SENT_BASIS = "regulator step recorded as sent by the person"
APPEAL_BASIS = "no statutory appeal deadline is computed; the pack gives no fixed filing window"
# The queue already labels the bucket "Needs you"; the action carries no second prefix.
NEEDS_REPLY_ADDRESS = "add a reply address for this person before an appeal can be drafted"
RELIST_DAYS = 90
# No whitespace, control, bidi or zero-width characters, and a length cap, so a
# hostile message cannot smuggle terminal escapes or 10 kB of text into a link.
# A link that reaches the cap was cut, so check_links never approves it.
# A "](" ends the match so a Markdown link target is not glued onto its label.
URL_MAX = 2000
URL_RE = re.compile(  # {1,2000} is URL_MAX
    r"https?://(?:(?!\]\()[^\s<>\"'\x00-\x1f\x7f-\x9f​-‏ -‮⁠-⁯﻿]){1,2000}", re.I)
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
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import ryd_laws  # noqa: PLC0415
    return ryd_laws


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def local_today() -> date:
    """Local calendar day (the person's day), like the law commands."""
    return datetime.now().date()


def default_today() -> date:
    """The date commands use when --on is omitted, and the one place that decides it.

    It is the person's local date, as the law commands use: at 16:35 in Los Angeles the
    UTC date is already tomorrow, and `next --on <today>` must still save its drafts.
    Delegates to local_today(), the single source.
    """
    return local_today()


_LOCAL_TODAY = local_today
_DEFAULT_TODAY = default_today


def person_today(tz_name: str | None) -> date:
    """Calendar day in the person's stored IANA timezone, honoring default_today()/local_today() overrides."""
    if default_today is not _DEFAULT_TODAY or local_today is not _LOCAL_TODAY:
        return default_today()
    tz = (tz_name or "").strip()
    if tz and tz.upper() not in ("UTC", "ETC/UTC", "GMT"):
        try:
            return datetime.now(zoneinfo.ZoneInfo(tz)).date()
        except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
            pass
    return default_today()


def local_iso(when_utc: str, tz_name: str | None) -> str:
    """Format a UTC ISO timestamp in the person's stored timezone for occurred_at_local."""
    tz = (tz_name or "").strip()
    if not tz or tz.upper() in ("UTC", "ETC/UTC", "GMT"):
        return when_utc
    try:
        zi = zoneinfo.ZoneInfo(tz)
        dt = datetime.fromisoformat(when_utc.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(zi).isoformat(timespec="seconds")
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        return when_utc


def utc_iso(dt: datetime | None = None) -> str:
    dt = dt or utcnow()
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_day(value: str | date | None, fallback: date | None = None) -> date:
    laws = _laws()
    if value is None:
        if fallback is None:
            raise ValueError("missing date")
        return fallback
    return laws.parse_date(value)


def display_safe(text: Any, limit: int = 80) -> str:
    """Printable, single-line, bounded text for anything taken from a message."""
    hidden = "​‎‏⁠﻿"
    clean = "".join(ch if ch.isprintable() and ch not in hidden else " " for ch in str(text or ""))
    clean = " ".join(clean.split())
    if len(clean) > limit:
        clean = clean[: max(limit - 3, 0)] + "..."
    return clean


def check_not_future(day: date, label: str, today: date) -> None:
    """Reject a date after ``today``. When ``today`` is the real UTC or local calendar
    date, a date equal to either calendar date is accepted (they can differ by a day)."""
    utc_today, local_today = utcnow().date(), datetime.now().date()
    limit = max(utc_today, local_today) if today in (utc_today, local_today) else today
    if day > limit:
        raise ValueError(f"{label} {day.isoformat()} is after {today.isoformat()}; use the date it really happened")


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


_SUBJECT_LINE_RE = re.compile(r"(?im)^(subject:[ \t]*[^\n]*?)(?:\n|$)")


def normalize(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u2014", " ").replace("\u2013", " ").replace("\u2019", "'")
    # Terminate a leading Subject: header and blank-line paragraph breaks with a sentence stop
    # so headers and HTML block headings do not bleed negation/condition cues into the next sentence.
    lines = text.split("\n")
    if lines and lines[0].lower().startswith("subject:"):
        head = lines[0].rstrip()
        if head and head[-1] not in ".!?;":
            lines[0] = head + "."
    text = "\n".join(lines)
    text = re.sub(
        r"([^\s.!?;])[ \t]*\n[ \t]*\n+",
        r"\1. ",
        text,
    )
    text = text.lower()
    return re.sub(r"\s+", " ", text).strip()


def strip_dashes(text: str) -> str:
    """User-facing letters use commas where a source template used a dash.

    Run it on template source only. A name such as "Smith-Jones" or a URL with "--" is data.
    """
    return re.sub(r"[ \t]*(?:\u2014|\u2013|--)[ \t]*", ", ", text)


_QUOTE_CUTS = (
    re.compile(r"(?im)^[ \t]*-{2,}[ \t]*(?:original|forwarded) message[ \t]*-{2,}[ \t]*$"),
    re.compile(r"(?im)^on\s[^\n]{0,200}(?:\n[^\n]{0,100})?\bwrote:[ \t]*$"),
    re.compile(r"(?im)^from:[ \t]+[^\n]+\r?\n(?:sent|date):[ \t]+[^\n]+\r?\n(?:to:[ \t]+[^\n]+\r?\n)?subject:"),
    re.compile(r"(?im)^[ \t]*_{5,}[ \t]*$"),
)
# Words that make a removal claim a promise or a condition rather than a fact.
_FUTURE_CUE = re.compile(
    r"\b(?:once|when|until|if|as soon as|will be|will notify|will let you know|"
    r"will confirm|will send|will receive|so that)\b"
)
# Any of these in the sentence makes a removal claim a promise, a condition or a limit.
_REMOVAL_CONDITION = re.compile(
    r"\b(?:within|only after|once|until|cannot be|can't be|will be|will receive|"
    r"after (?:you|your (?:listing|profile|record|information|data|page)|it (?:is|has been))|"
    r"before (?:you|your|we)|if|when|unless|may be|pending verification)\b"
)
_QUEUE_REMOVAL = re.compile(
    r"\b(?:request|ticket|case|inquiry)\s+(?:has been|was|is)\s+removed\s+from\s+(?:our\s+|the\s+)?queue\b"
)
# A form sentence that acknowledges a form already sent is not an ask to use one.
_FORM_ACK = re.compile(
    r"\b(?:received|submission|thank you for submitting|"
    r"(?:you|was|were|been|have|has|already|you've) submitted)\b"
)
_FORM_ASK_BEFORE = re.compile(
    r"\b(?:please\s+(?:visit|go to|use|submit|complete|fill out)|you must use|kindly use)\b"
)
_ID_NEGATION_CTX = re.compile(
    r"\b(?:do not|don't|never|no need(?: to| for)?|not required to|not need to|won't|will not)\s+"
    r"(?:need\s+to\s+|have\s+to\s+)?(?:ask|request|require|send|upload|provide|email|submit|attach|share|collect)\b"
    r"|\bwithout\s+(?:needing|requiring)\b"
    r"|\bno\s+(?:government|photo|valid|state[- ]issued)?\s*id\s+(?:is\s+)?(?:needed|required)\b"
)
_ID_POSITIVE_ASK = re.compile(
    r"\b(?:please\s+(?:send|upload|provide|attach|submit)|must\s+(?:send|upload|provide|attach|submit)|"
    r"without\s+(?:a\s+|your\s+)?(?:copy\s+of\s+)?(?:your\s+)?)\b"
)
_SOFT_REFUSAL = frozenset({
    "we are unable to delete",
    "cannot delete",
    "unable to delete",
    "unable to remove",
    "not able to remove",
    "not able to delete",
    "cannot remove",
    "can't remove",
    "could not remove",
    "cannot comply",
    "unable to comply",
    "unable to fulfill",
    "cannot fulfill",
})
_CACHE_DISCLAIMER = re.compile(
    r"\b(?:cached|cache|google|bing|yahoo|search engine|search results|third[- ]party)\b"
)
_REFUSAL_REDIRECT = re.compile(
    r"\b(?:until you|before you|unless you|via email|by email|through email|over email|"
    r"without (?:more |additional )?(?:details|information|verification|confirming|"
    r"(?:a\s+|your\s+)?(?:copy\s+of\s+)?(?:your\s+)?(?:photo |government[- ]issued |valid )?(?:id|driver|passport)))\b"
)
_SENTENCE_END = re.compile(r"[.!?;](?:\s|$)")
WINDOW = 40


def strip_quoted(text: str) -> str:
    """Drop quoted original text: ``>`` lines and anything after an original-message marker."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    # Preserve leading Subject: / [dsn] headers added by parse_eml so they do not fool the
    # bottom-post guard into thinking an "On ... wrote:" line has top-posted text above it.
    prefix_lines: list[str] = []
    body = text
    while body:
        head, sep, rest = body.partition("\n")
        low_head = head.lower()
        if (not prefix_lines and low_head.startswith("subject:")) or (
            prefix_lines and head == "[dsn] multipart/report"
        ):
            prefix_lines.append(head)
            body = rest if sep else ""
        else:
            break
    for rx in _QUOTE_CUTS:
        match = rx.search(body)
        # An "On ... wrote:" line with nothing above it means a bottom-posted reply: keep the text.
        if match and (rx is _QUOTE_CUTS[0] or body[:match.start()].strip()):
            body = body[:match.start()]
    kept = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith(">"))
    final_body = kept if kept.strip() else (body if body.strip() else "")
    if prefix_lines:
        return ("\n".join(prefix_lines) + ("\n" + final_body if final_body else "")).strip()
    return final_body


@lru_cache(maxsize=None)
def _phrase_rx(phrase: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])")


def _sentence_index(low: str) -> tuple[list[int], list[int]]:
    """Precompute sentence boundary positions in O(N) once per classify()."""
    starts: list[int] = []
    ends: list[int] = []
    for m in _SENTENCE_END.finditer(low):
        starts.append(m.start())
        ends.append(m.end())
    return starts, ends


def _sentence_bounds(
    low: str,
    start: int,
    end: int,
    index: tuple[list[int], list[int]] | None = None,
) -> tuple[int, int]:
    if index is not None:
        m_starts, m_ends = index
        left_i = bisect_right(m_ends, start) - 1
        left = m_ends[left_i] if left_i >= 0 else 0
        right_i = bisect_left(m_starts, end)
        right = m_starts[right_i] + 1 if right_i < len(m_starts) else len(low)
        return left, right
    left = 0
    for m in _SENTENCE_END.finditer(low, 0, start):
        left = m.end()
    nxt = _SENTENCE_END.search(low, end)
    return left, (nxt.start() + 1 if nxt else len(low))


def _hit_ok(
    cls: str,
    low: str,
    start: int,
    end: int,
    phrase: str = "",
    index: tuple[list[int], list[int]] | None = None,
) -> bool:
    """False when this occurrence is negated, conditional, or a promise about the future."""
    if cls not in ("removed", "needs_id", "use_form", "refused"):
        return True
    left, right = _sentence_bounds(low, start, end, index)
    sent = low[left:right]
    before = low[max(left, start - WINDOW):start]
    if cls == "refused":
        if phrase in _SOFT_REFUSAL:
            if _CACHE_DISCLAIMER.search(sent) or _REFUSAL_REDIRECT.search(sent):
                return False
        return True
    if cls == "use_form":
        if _FORM_ASK_BEFORE.search(low[left:end]) is not None:
            return True
        if phrase in ("please use our form", "use the form", "submit the form"):
            return True
        return _FORM_ACK.search(sent) is None
    if cls == "removed":
        if _QUEUE_REMOVAL.search(sent):
            return False
        if any(block in sent for block in REMOVED_BLOCK):
            return False
        if _REMOVAL_CONDITION.search(sent):
            return False
        return _FUTURE_CUE.search(before) is None
    prefix = low[left:start]
    if _ID_NEGATION_CTX.search(prefix):
        last_neg = max(m.end() for m in _ID_NEGATION_CTX.finditer(prefix))
        if _ID_POSITIVE_ASK.search(prefix[last_neg:]):
            return True
        return False
    return True


def classify(text: str) -> dict[str, Any]:
    """Return the winning class, the phrases that fired, and any other hits."""
    low = normalize(strip_quoted(text or ""))
    sent_index = _sentence_index(low)
    hits: list[tuple[str, str]] = []
    for cls, phrases in RULES:
        for phrase in phrases:
            if phrase not in low:
                continue
            if any(
                _hit_ok(cls, low, m.start(), m.end(), phrase, sent_index)
                for m in _phrase_rx(phrase).finditer(low)
            ):
                hits.append((cls, phrase))
    if not hits:
        return {
            "reply_class": "unknown",
            "matched_phrases": [],
            "also_matched": [],
            "explanation": "No rule matched. Ask the user what the reply means.",
        }
    winner = hits[0][0]
    id_shares_removal = False
    if winner == "needs_id" and any(cls == "removed" for cls, _ in hits):
        spans: dict[str, set[tuple[int, int]]] = {"needs_id": set(), "removed": set()}
        for cls, phrase in hits:
            if cls in spans:
                for m in _phrase_rx(phrase).finditer(low):
                    if _hit_ok(cls, low, m.start(), m.end(), phrase, sent_index):
                        spans[cls].add(_sentence_bounds(low, m.start(), m.end(), sent_index))
        id_shares_removal = bool(spans["needs_id"] & spans["removed"])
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
        "removal_in_id_sentence": id_shares_removal,
    }


def status_for(result: dict[str, Any]) -> str:
    """Map a classification to a case status. Removal is a claim, not gone."""
    winner = result["reply_class"]
    also = {row["reply_class"] for row in result.get("also_matched") or []}
    if winner in ("bounced", "refused", "unknown"):
        return STATUS_FOR[winner]
    if winner == "needs_id" and result.get("removal_in_id_sentence"):
        return STATUS_FOR[winner]
    # A clear removal sentence outranks a no-record or low-priority phrase beside it.
    if winner == "removed" or "removed" in also:
        return "claimed_removed"
    return STATUS_FOR[winner]


_HREF_RE = re.compile(r"""href\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.IGNORECASE)
# [^<>] keeps the tag strip linear: a run of '<' with no '>' fails at once, not after a rescan.
_TAG_RE = re.compile(r"<[^<>]*>")
# Browsers drop these from a URL before they parse it, so the guard must drop them too.
_URL_STRIP_RE = re.compile(r"[\t\n\r]")
# A plain part shorter than this is often a stub ("view this email in an HTML client").
STUB_PLAIN_CHARS = 200


_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
_ASCII_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_BAD_HOST_CATS = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs"})
_HREF_ENCODE_CHARS = frozenset(" '\"<>")


def _encode_href(url: str) -> str:
    """Percent-encode characters that URL_RE stops on so href targets are never split before '@'."""
    out: list[str] = []
    for ch in url:
        if (
            ch in _HREF_ENCODE_CHARS
            or ch.isspace()
            or not ch.isprintable()
            or unicodedata.category(ch) in _BAD_HOST_CATS
        ):
            out.append(quote(ch, safe=""))
        else:
            out.append(ch)
    return "".join(out).replace("](", "%5D(")


def _skip_hidden_html(markup: str) -> str:
    """Drop <!-- -->, <script> and <style> blocks in one forward pass (linear time).

    An unclosed one hides everything to the end of the text. Uses ASCII-only
    case folding so index offsets stay 1:1 with ``markup`` even for characters
    like U+0130 whose Unicode lowercase expands in length.
    """
    lower = markup.translate(_ASCII_LOWER)

    def name_ends(at: int) -> bool:  # like the regex \b after a tag name
        return not (at < len(lower) and (lower[at].isalnum() or lower[at] == "_"))

    out: list[str] = []
    i = 0
    while True:
        j = lower.find("<", i)
        if j < 0:
            out.append(markup[i:])
            break
        end = -1
        if lower.startswith("<!--", j):
            if lower.startswith("<!-->", j):
                end = j + 5
            elif lower.startswith("<!--->", j):
                end = j + 6
            else:
                close = lower.find("-->", j + 4)
                end = len(markup) if close < 0 else close + 3
        else:
            for name in ("script", "style"):
                after = j + 1 + len(name)
                if lower.startswith(name, j + 1) and name_ends(after):
                    close = lower.find("</" + name, after)
                    while close >= 0 and not name_ends(close + 2 + len(name)):
                        close = lower.find("</" + name, close + 1)
                    gt = lower.find(">", close + 2 + len(name)) if close >= 0 else -1
                    end = len(markup) if gt < 0 else gt + 1
                    break
        if end < 0:
            out.append(markup[i:j + 1])
            i = j + 1
            continue
        out.append(markup[i:j])
        out.append(" ")
        i = end
        if i >= len(markup):
            break
    return "".join(out)


_BLOCK_BREAK_RE = re.compile(
    r"</?(?:p|div|h[1-6]|li|tr|hr|blockquote|section|article)(?:[\s/][^<>]*)?>",
    re.IGNORECASE,
)
_BR_TAG_RE = re.compile(r"<br(?:[\s/][^<>]*)?>", re.IGNORECASE)


def _strip_html_blockquotes(markup: str) -> str:
    """Drop <blockquote>...</blockquote> quoted email blocks in linear time."""
    lower = markup.translate(_ASCII_LOWER)
    out: list[str] = []
    i = 0
    depth = 0
    while True:
        j = lower.find("<", i)
        if j < 0:
            if depth == 0:
                out.append(markup[i:])
            break
        if depth == 0:
            out.append(markup[i:j])
        if lower.startswith("<blockquote", j):
            after = j + 11
            if after < len(lower) and not (lower[after].isalnum() or lower[after] == "_"):
                gt = lower.find(">", after)
                if gt < 0:
                    if depth == 0:
                        out.append(markup[j:])
                    break
                depth += 1
                i = gt + 1
                continue
        elif lower.startswith("</blockquote", j):
            after = j + 12
            if after < len(lower) and not (lower[after].isalnum() or lower[after] == "_"):
                gt = lower.find(">", after)
                if gt < 0:
                    break
                if depth > 0:
                    depth -= 1
                i = gt + 1
                continue
        if depth == 0:
            out.append("<")
        i = j + 1
    return "".join(out)


def _html_to_text(markup: str) -> tuple[str, list[str]]:
    """Visible text with entities decoded, plus the http(s) href values the tags would have hidden."""
    links: list[str] = []
    seen: set[str] = set()
    markup = _skip_hidden_html(markup)  # comments, scripts and styles are not visible links
    stripped_bq = _strip_html_blockquotes(markup)
    # Keep stripped version only when visible non-quoted text remains (mirrors strip_quoted fallback).
    if _TAG_RE.sub(" ", stripped_bq).strip():
        markup = stripped_bq
    for match in _HREF_RE.finditer(markup):
        url = html.unescape(next(g for g in match.groups() if g is not None))
        url = _URL_STRIP_RE.sub("", url).strip()
        if url.lower().startswith(("http://", "https://")):
            url = _encode_href(url)
            if url not in seen:
                seen.add(url)
                links.append(url)
    text = _BLOCK_BREAK_RE.sub("\n\n", markup)
    text = _BR_TAG_RE.sub("\n", text)
    text = _TAG_RE.sub(" ", text)
    return html.unescape(text), links


_NON_EMAIL_CHARSETS = frozenset({
    "idna", "punycode", "unicode_escape", "raw_unicode_escape", "undefined",
})


def _part_text(part: Any) -> str:
    """Decode one text part. An unknown or broken charset decodes the payload alone, never the whole raw message."""
    raw_charset = part.get_content_charset() or "utf-8"
    norm_charset = raw_charset.strip().lower().replace("-", "_")
    safe_charset = bool(norm_charset) and norm_charset not in _NON_EMAIL_CHARSETS and "\x00" not in raw_charset
    if safe_charset:
        try:
            payload = part.get_content()
        except Exception:
            payload = None
        if isinstance(payload, str):
            return payload
    data = part.get_payload(decode=True)
    if not isinstance(data, bytes):
        return ""
    if safe_charset:
        try:
            decoded = data.decode(raw_charset, errors="replace")
            if isinstance(decoded, str):
                return decoded
        except (LookupError, UnicodeError, ValueError, TypeError):
            pass
    return data.decode("utf-8", errors="replace")


def _with_links(text: str, links: list[str]) -> str:
    if not links:
        return text
    existing = set(extract_urls(text))
    missing = [url for url in links if url not in existing]
    return text + ("\n" + "\n".join(missing) if missing else "")


MAX_REPLY_BYTES = 2_000_000
# Linear: a scan only starts at "<" and stops at the next "<" or ">", so many "<" cannot go quadratic.
_TAG_RE = re.compile(r"<[^<>]*>")
_EML_LEAD_HEADERS = (
    "from:",
    "return-path:",
    "subject:",
    "received:",
    "delivered-to:",
    "arc-seal:",
    "dkim-signature:",
    "mime-version:",
    "message-id:",
    "x-received:",
)


def _strip_eml_bom(raw: bytes) -> bytes:
    """Normalize a leading UTF-32/UTF-16/UTF-8 BOM before RFC 5322 parsing."""
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return raw.decode("utf-32", errors="replace").encode("utf-8")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="replace").encode("utf-8")
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:]
    return raw


def _iter_body_text_parts(msg: Any) -> list[Any]:
    """Walk MIME body parts without descending into attachments or embedded message/* parts."""
    out: list[Any] = []
    stack = [msg]
    while stack:
        part = stack.pop()
        disp = (part.get_content_disposition() or "").lower()
        if disp == "attachment":
            continue
        maintype = (part.get_content_maintype() or "").lower()
        if maintype == "message":
            continue
        if part.is_multipart():
            children = part.get_payload()
            if isinstance(children, list):
                stack.extend(reversed(children))
            continue
        if maintype == "text":
            out.append(part)
    return out


def parse_eml(raw: bytes) -> tuple[str, str]:
    try:
        return _parse_eml(raw)
    except (RecursionError, email.errors.MessageError) as exc:
        raise ValueError("cannot parse message") from exc


def _clean_domain(domain: str) -> str:
    raw = (domain or "").strip().strip(".").lower()
    if raw.startswith("www."):
        raw = raw[4:]
    return raw if _valid_host(raw) else ""


def _extract_from_domain(msg: Any) -> str:
    """Extract one validated sender domain from RFC 5322 From headers; empty on conflict or invalid host."""
    raw_headers = [str(val) for val in (msg.get_all("from") or []) if val]
    if not raw_headers:
        return ""
    domains: set[str] = set()
    for _name, addr in email.utils.getaddresses(raw_headers):
        if "@" not in addr:
            continue
        dom = _clean_domain(addr.rsplit("@", 1)[-1])
        if not dom:
            return ""
        domains.add(dom)
    return next(iter(domains)) if len(domains) == 1 else ""


def _parse_eml(raw: bytes) -> tuple[str, str]:
    msg = email.message_from_bytes(_strip_eml_bom(raw), policy=policy.default)
    subject = str(msg.get("subject") or "")
    from_domain = _extract_from_domain(msg)
    ctype = (msg.get_content_type() or "").lower()
    dsn = ctype.startswith("multipart/report")
    plain: list[str] = []
    markup: list[str] = []
    for part in _iter_body_text_parts(msg):
        kind = part.get_content_type()
        if kind == "text/plain":
            plain.append(_part_text(part))
        elif kind == "text/html":
            markup.append(_part_text(part))
    html_text = ""
    links: list[str] = []
    seen_links: set[str] = set()
    for chunk in markup:
        text, found = _html_to_text(chunk)
        html_text += "\n" + text
        for url in found:
            if url not in seen_links:
                seen_links.add(url)
                links.append(url)
    body = "\n".join(plain).strip()
    if not body:
        body = html_text.strip()
    elif markup and (len(body) < STUB_PLAIN_CHARS or classify(body)["reply_class"] == "unknown"):
        body = strip_quoted(body).strip() + "\n\n" + strip_quoted(html_text).strip()
    body = _with_links(body, links).strip() if (body or links) else ""
    # A message with no body is empty, whatever its subject says.
    if not body and not dsn:
        return "", from_domain
    chunks = [f"Subject: {subject}"]
    if dsn:
        chunks.append("[dsn] multipart/report")
    chunks.append(body)
    return "\n".join(chunks), from_domain


def _decode_bytes(raw: bytes) -> tuple[str, bytes]:
    """Decode a message file saved by any common tool.

    UTF-32 / UTF-16 with a BOM (PowerShell redirection, Notepad "Unicode") and
    UTF-8 with a BOM are recognised; otherwise strict UTF-8, then cp1252
    (Outlook, Notepad "ANSI"). Returns the text and the bytes to hand to the
    .eml parser (UTF-8 re-encoded for UTF-16/UTF-32 input, BOM stripped).
    """
    if raw.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        text = raw.decode("utf-32", errors="replace")
        return text, text.encode("utf-8")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = raw.decode("utf-16", errors="replace")
        return text, text.encode("utf-8")
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        return raw.decode("utf-8"), raw
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace"), raw


def _looks_like_eml(name: str, text: str) -> bool:
    if name.endswith(".eml"):
        return True
    head = text[:2048].lstrip().lower()
    if head.startswith(_EML_LEAD_HEADERS):
        return True
    if head.startswith("date:"):
        header_block = head.replace("\r\n", "\n").split("\n\n", 1)[0]
        return any(
            line.startswith(("from:", "subject:", "to:", "mime-version:", "message-id:"))
            for line in header_block.splitlines()[1:]
        )
    return False


def read_message(path: Path) -> tuple[str, str]:
    if not path.is_file():
        raise ValueError(f"reply file not found: {path}")
    with path.open("rb") as handle:
        raw = handle.read(MAX_REPLY_BYTES + 1)
    if len(raw) > MAX_REPLY_BYTES:
        raise ValueError("reply file larger than 2 MB; paste the relevant text instead")
    text, eml_bytes = _decode_bytes(raw)
    if _looks_like_eml(path.name.lower(), text):
        return parse_eml(eml_bytes)
    return text, ""


def _valid_host(raw_host: str) -> bool:
    """True only for a syntactically valid hostname or IPv6 literal with no invisible/fullwidth chars."""
    if not raw_host or len(raw_host) > 253:
        return False
    for ch in raw_host:
        if (
            not ch.isprintable()
            or ch.isspace()
            or unicodedata.category(ch) in _BAD_HOST_CATS
            or ch in "\\\uff3c/@"
            or "\uff00" <= ch <= "\uffef"
        ):
            return False
    if ":" in raw_host:
        try:
            ipaddress.ip_address(raw_host)
            return True
        except ValueError:
            return False
    try:
        ascii_host = raw_host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return False
    if not ascii_host or len(ascii_host) > 253 or ascii_host.startswith(".") or ascii_host.endswith("."):
        return False
    labels = ascii_host.split(".")
    return all(_ASCII_LABEL_RE.fullmatch(label) is not None for label in labels)


def _host(url: str) -> str:
    try:
        # Browsers treat a backslash as a slash in http(s) URLs; urlparse does not.
        host = (urlparse(url.replace("\\", "/")).hostname or "").lower().strip(".")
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


_SUSPICIOUS_TAIL_CATS = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})


def _has_suspicious_tail(tail: str) -> bool:
    """True when URL_RE stopped at an invisible/control char or delimiter before '@'."""
    if not tail:
        return False
    ch0 = tail[0]
    if ch0 not in " \t\r\n" and (not ch0.isprintable() or unicodedata.category(ch0) in _SUSPICIOUS_TAIL_CATS):
        # Stop at control/bidi/zero-width char inside a non-whitespace token (e.g. \u200b@evil or \u200b.evil).
        rest = tail.lstrip(ch0)
        return bool(rest) and not rest[0].isspace()
    if ch0 in "'\"<>" or tail.startswith("]("):
        tok = tail.split(None, 1)[0]
        if tok.lower().startswith(("](http://", "](https://")):
            return False
        if tok.startswith("]("):
            tok = tok[2:]
        tok = tok.lstrip("'\"<>")
        if "@" in tok.split("/", 1)[0]:
            return True
    return False


def _url_tokens(text: str) -> list[tuple[str, bool, bool]]:
    """(url, cut, suspicious_tail) tuples from text."""
    src = text or ""
    out: list[tuple[str, bool, bool]] = []
    seen: dict[str, int] = {}
    for match in URL_RE.finditer(src):
        raw = match.group(0)
        body = raw.split("://", 1)[1] if "://" in raw else raw
        cut = len(body) >= URL_MAX
        suspicious = _has_suspicious_tail(src[match.end():match.end() + 256])
        url = raw.rstrip(").,;]>")
        if url in seen:
            idx = seen[url]
            prev_url, prev_cut, prev_susp = out[idx]
            out[idx] = (prev_url, prev_cut or cut, prev_susp or suspicious)
            continue
        seen[url] = len(out)
        out.append((url, cut, suspicious))
    return out


def _url_matches(text: str) -> list[tuple[str, bool]]:
    """(url, cut) pairs. cut is True when URL_RE stopped at its length cap, so the
    host it parsed may not be the host a browser would open."""
    return [(url, cut) for url, cut, _susp in _url_tokens(text)]


def extract_urls(text: str) -> list[str]:
    return [url for url, _cut, _susp in _url_tokens(text)]


def check_links(text: str, allowed_urls: list[str]) -> list[dict[str, Any]]:
    """Say which links an agent may open. Official HTTPS broker hosts only."""
    # Full hosts, not the last two labels: the stdlib has no public-suffix list, so a two-label
    # root such as co.uk or herokuapp.com would otherwise match every unrelated site beneath it.
    allowed = {h for url in allowed_urls if (h := _host(url)) and _valid_host(h)}
    allowed.discard("")
    rows = []
    for url, cut, suspicious in _url_tokens(text):
        # Keep the whole link (URL_RE caps it at 2000): a long verify token must not come back cut.
        full = display_safe(url, URL_MAX)
        truncated = cut or (full.endswith("...") and len(" ".join(url.split())) > URL_MAX)
        if truncated:
            # The real host may lie past the cut (after an '@', say), so never compare it.
            rows.append({"url": full, "truncated": True, "host": "", "ok_to_open": False,
                         "reason": "link too long to check; do not open"})
            continue
        if suspicious:
            rows.append({"url": full, "truncated": False, "host": "", "ok_to_open": False,
                         "reason": "ambiguous URL boundary; do not open"})
            continue
        try:
            raw_parsed = urlparse(url)
            browser_parsed = urlparse(url.replace("\\", "/"))
        except ValueError:
            rows.append({"url": full, "truncated": False, "host": "", "ok_to_open": False,
                         "reason": "unparsed host"})
            continue
        raw_host = _host(url)
        if not raw_host or not _valid_host(raw_host):
            rows.append({"url": full, "truncated": False, "host": "", "ok_to_open": False,
                         "reason": "unparsed host"})
            continue
        reg = registrable(raw_host)
        host = display_safe(raw_host)
        after_scheme = url.split("://", 1)[1] if "://" in url else ""
        raw_auth = re.split(r"[/?#]", after_scheme, maxsplit=1)[0]
        if "\\" in raw_auth or "\uff3c" in raw_auth:
            rows.append({
                "url": full, "truncated": False, "host": host, "ok_to_open": False,
                "reason": "ambiguous URL with backslash in host; do not open",
            })
            continue
        if (
            "@" in (raw_parsed.netloc or "")
            or "@" in (browser_parsed.netloc or "")
            or browser_parsed.username is not None
            or browser_parsed.password is not None
        ):
            rows.append({
                "url": full, "truncated": False, "host": host, "ok_to_open": False,
                "reason": "link contains embedded credentials (@); do not open",
            })
            continue
        if (browser_parsed.scheme or "").lower() != "https":
            rows.append({
                "url": full, "truncated": False, "host": host, "ok_to_open": False,
                "reason": "unencrypted http link; do not open",
            })
            continue
        if reg in SHORTENERS or raw_host in SHORTENERS:
            rows.append({
                "url": full, "truncated": False, "host": host, "ok_to_open": False,
                "reason": "shortener; do not open",
            })
            continue
        if not allowed:
            rows.append({
                "url": full, "truncated": False, "host": host, "ok_to_open": False,
                "reason": "broker domain unverified; do not open until it is checked against the broker's official site",
            })
            continue
        if any(raw_host == known or raw_host.endswith("." + known) for known in allowed):
            rows.append({
                "url": full, "truncated": False, "host": host, "ok_to_open": True,
                "reason": "host matches the broker domain on the case",
            })
        else:
            rows.append({
                "url": full, "truncated": False, "host": host, "ok_to_open": False,
                "reason": "host does not match the broker domain on the case",
            })
    return rows


def guidance_for(result: dict[str, Any], links: list[dict[str, Any]], appeal: bool = True) -> list[str]:
    cls = result["reply_class"]
    also = {row["reply_class"] for row in result.get("also_matched") or []}
    lines: list[str] = []
    if cls == "needs_id" or "needs_id" in also:
        lines.extend(ID_GUIDANCE)
    if cls == "verify_link" or "verify_link" in also or links:
        lines.extend(VERIFY_GUIDANCE)
        for link in links:
            flag = "open only if you re-check the host" if link["ok_to_open"] else "do not open"
            shown = display_safe(link["host"], 80) if link.get("host") else "(host omitted)"
            lines.append(f"{flag}: {shown} ({link['reason']})")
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
        if appeal:
            lines.append("Do not send a new letter until the person approves a draft.")
        else:
            lines.append(
                "No appeal is available in this pack. Ask the person whether to prepare a regulator complaint."
            )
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


def _iso_date(val: Any) -> date | None:
    """Safe ISO date parser: malformed stored values degrade to None instead of crashing."""
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    if not isinstance(val, str) or not val.strip():
        return None
    try:
        return date.fromisoformat(val.strip()[:10])
    except ValueError:
        return None


def _scrub_broker(raw: Any) -> str:
    """Privacy-safe broker display name matching ryd_report.clean()."""
    try:
        import ryd_report  # noqa: PLC0415
        return ryd_report.clean(raw or "Unknown broker")
    except Exception:
        return display_safe(raw or "Unknown broker", 40) or "Unknown broker"


def statutory_deadline(
    *,
    region: str,
    country: str = "US",
    received_on: date | None,
    today: date,
    attested: bool,
    rights: list[str],
    extended: bool = False,
    universal: bool = False,
    controller_covered: bool = False,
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
    if (country or "US").strip().upper() != "US":
        empty["basis"] = f"unverified: non-US residency ({(country or '').strip().upper()}); no US state pack applies"
        empty["reason"] = "non_us"
        return empty
    if universal:
        empty["basis"] = "unverified: voluntary request; the universal pack sets no statutory clock"
        empty["reason"] = "universal"
        return empty
    packs = laws.load_packs()
    try:
        sel = laws.select_pack(
            packs, region, on=received_on, today=today, attested=attested,
            controller_covered=controller_covered,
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


def appeal_available(
    region: str, received_on: date | None, today: date, attested: bool,
    *, country: str = "US", controller_covered: bool = False,
    universal: bool = False, pack_id: str | None = None, pack_version: str | None = None,
) -> tuple[bool, str]:
    if received_on is None:
        return False, "unverified: no receipt date, so no appeal clock"
    if (country or "US").strip().upper() != "US":
        return False, f"unverified: non-US residency ({(country or '').strip().upper()}); no US state appeal pack"
    if universal:
        return False, "unverified: voluntary request; no statutory appeal"
    laws = _laws()
    try:
        sel = laws.select_pack(
            laws.load_packs(), region, on=received_on, today=today, attested=attested,
            controller_covered=controller_covered,
        )
    except laws.LawError as exc:
        return False, f"unverified: {exc}"
    if sel.universal:
        return False, f"unverified: {sel.reason}; no statutory appeal"
    if pack_id and (sel.pack.get("pack_id") != pack_id or sel.pack.get("pack_version") != pack_version):
        return False, f"unverified: request used {pack_id}@{pack_version}, loaded pack is {sel.pack_ref}"
    ap = sel.pack["clocks"].get("appeal") or {}
    if ap.get("available"):
        return True, f"appeal in {sel.pack_ref}"
    note = ap.get("note") or "this pack has no statutory appeal"
    return False, note


def appeal_reminder(
    region: str, received_on: date | None, sent_on: date, attested: bool,
    *, country: str = "US", controller_covered: bool = False,
    universal: bool = False, pack_id: str | None = None, pack_version: str | None = None,
) -> tuple[str, str]:
    """Reminder date for an appeal the person sent, in calendar days from the send date.

    The statutory appeal clock runs from the controller's receipt of the appeal, which is not
    recorded, so this is always unverified. The pack is read as of the send date so the date
    does not move later.
    """
    why = "no receipt date"
    if universal:
        why = "voluntary request; no statutory appeal"
    elif received_on is not None and (country or "US").strip().upper() == "US":
        laws = _laws()
        try:
            sel = laws.select_pack(
                laws.load_packs(), region, on=received_on, today=sent_on, attested=attested,
                controller_covered=controller_covered,
            )
        except laws.LawError as exc:
            sel, why = None, str(exc)
        if sel is not None and sel.universal:
            why = sel.reason
        elif sel is not None and pack_id and (
            sel.pack.get("pack_id") != pack_id or sel.pack.get("pack_version") != pack_version
        ):
            why = f"request used {pack_id}@{pack_version}, loaded pack is {sel.pack_ref}"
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
    elif (country or "US").strip().upper() != "US":
        why = f"non-US residency ({(country or '').strip().upper()})"
    due = sent_on + timedelta(days=UNVERIFIED_REMINDER_DAYS)
    return due.isoformat(), (
        f"unverified: {why}. Operational reminder {UNVERIFIED_REMINDER_DAYS} calendar days after the "
        f"appeal was sent on {sent_on.isoformat()}, not a statutory deadline."
    )


def _due_in(due_on: str | None, today: date) -> str:
    parsed = _iso_date(due_on)
    if parsed is None:
        return "-"
    delta = (parsed - today).days
    if delta < 0:
        return f"{-delta}d overdue"
    if delta == 0:
        return "today"
    return f"in {delta}d"


def _reminder(received_on: str | None) -> str | None:
    parsed = _iso_date(received_on)
    if parsed is None:
        return None
    return (parsed + timedelta(days=UNVERIFIED_REMINDER_DAYS)).isoformat()


def _attested_for(row: dict[str, Any]) -> bool:
    """True when the stored attestation and the person's region name the same state."""
    if (row.get("country") or "US").strip().upper() != "US":
        return False
    norm = _laws().normalize_region
    attested = norm(row.get("attested_region"))
    return bool(attested and attested == norm(row.get("region")))


def plan_case(row: dict[str, Any], today: date) -> dict[str, Any]:
    """Read-only next step for one case or one privacy request."""
    received = _iso_date(row.get("received_on"))
    attested = _attested_for(row)
    country = (row.get("country") or "US").strip().upper()
    covered = bool(row.get("controller_covered"))
    deadline = statutory_deadline(
        region=row.get("region") or "",
        country=country,
        received_on=received,
        today=today,
        attested=attested,
        rights=list(row.get("rights") or ["delete", "opt_out"]),
        extended=bool(row.get("extended")),
        universal=bool(row.get("universal")),
        controller_covered=covered,
        pack_id=row.get("pack_id"),
        pack_version=row.get("pack_version"),
    )
    rung = int(row.get("silence_rung") or 0)
    status = row.get("status") or "waiting"
    reply_class = row.get("reply_class")
    due_on = deadline["due_on"]
    basis = deadline["basis"]
    verified = bool(deadline["verified"])
    wait_anchor_d = _iso_date(row.get("wait_anchor"))
    w_days = row.get("wait_days") or deadline.get("days")
    w_type = row.get("wait_day_type") or deadline.get("day_type")
    w_cite = row.get("wait_cite") or deadline.get("cite")
    if rung >= 3:
        due_on, basis, verified = None, REGULATOR_SENT_BASIS, False
    elif rung > 0 and wait_anchor_d and w_days and w_type:
        due_on = escalation_due(
            wait_anchor_d, int(w_days), w_type,
        ).isoformat()
        basis = (
            f"operational escalation, {w_days} {w_type} days "
            f"from {wait_anchor_d.isoformat()}"
            + (f" ({w_cite})" if w_cite else "")
            + ". Whether the statute requires another period is unverified."
        )
        verified = False
    due_d = _iso_date(due_on)
    passed = due_d is not None and today > due_d
    reminder = _reminder(row.get("received_on"))
    reminder_d = _iso_date(reminder)
    reminder_passed = reminder_d is not None and today > reminder_d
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
        appeal_sent_d = _iso_date(row.get("appeal_sent_on"))
        appeal_sent = appeal_sent_d.isoformat() if appeal_sent_d else None
        drafted = (row.get("draft_kind"), row.get("draft_status"))
        ok, why = False, ""
        if appeal_sent_d:
            reminder_on, reminder_basis = appeal_reminder(
                row.get("region") or "", received, appeal_sent_d, attested,
                country=country, controller_covered=covered,
                universal=bool(row.get("universal")),
                pack_id=row.get("pack_id"), pack_version=row.get("pack_version"),
            )
        else:
            ok, why = appeal_available(
                row.get("region") or "", received, today, attested,
                country=country, controller_covered=covered,
                universal=bool(row.get("universal")),
                pack_id=row.get("pack_id"), pack_version=row.get("pack_version"),
            )
        if rung >= 3:
            bucket, ask_user = "waiting", False
            action = "regulator step recorded as sent; no further draft"
            due_on, basis, verified = None, "unverified: regulator step recorded as sent; no further clock", False
        elif appeal_sent and drafted == ("appeal", "sent"):
            # No reply since the appeal went out: wait until the reminder, then offer the regulator rung.
            due_on, basis, verified = reminder_on, reminder_basis, False
            rem_d = _iso_date(reminder_on)
            if rem_d and today > rem_d:
                bucket, draft_kind = "overdue", "regulator"
                action = f"appeal sent {appeal_sent} has no answer past its reminder; regulator draft awaiting approval"
            else:
                bucket, ask_user = "waiting", False
                action = "appeal marked sent; waiting on the controller"
        elif appeal_sent and drafted == ("regulator", "awaiting_approval"):
            draft_kind = "regulator"
            action = f"regulator draft awaiting approval after the appeal sent {appeal_sent}"
            due_on, basis, verified = reminder_on, reminder_basis, False
            rem_d = _iso_date(reminder_on)
            if rem_d and today > rem_d:
                bucket = "overdue"
        elif appeal_sent:
            # A refusal recorded after the appeal was sent answers the appeal: no second appeal.
            draft_kind = "regulator"
            action = f"appeal sent {appeal_sent} was refused; regulator draft awaiting approval"
            due_on, verified = None, False
            basis = (f"unverified: refused again after the appeal sent {appeal_sent}; "
                     "no further statutory clock is computed")
        elif ok and not (row.get("inbox") or "").strip():
            # An appeal needs a reply address; never store a bracket placeholder as a ready draft.
            action = NEEDS_REPLY_ADDRESS
        elif ok:
            draft_kind = "appeal"
            action = "appeal draft awaiting approval"
            basis = APPEAL_BASIS
        else:
            action = f"broker refused. {why}"
            basis = why if str(why).lower().startswith("unverified") else f"unverified: {why}"
        if not appeal_sent and rung < 3:
            # No stale response deadline on a refusal; a sent appeal keeps the reminder set above.
            due_on, verified = None, False
    elif (reply_class in (None, "acknowledged") or status == "waiting") and passed and rung < 3:
        bucket = "overdue"
        draft_kind = DRAFT_BY_RUNG[rung]
        action = f"{draft_kind.replace('_', ' ')} draft awaiting approval"
        ask_user = True
    elif status == "needs_you" and reply_class in (None, "acknowledged"):
        bucket, action, ask_user = "needs_you", "listing still present on recheck", True
    elif reply_class in (None, "acknowledged") or status == "waiting":
        if rung >= 3:
            bucket = "waiting"
            action = "regulator step recorded as sent; no further draft"
            ask_user = False
        elif not verified and reminder_passed and reply_class in (None, "acknowledged") and rung == 0:
            bucket = "needs_you"
            action = "statutory deadline unverified; ask the user before any follow-up. No draft was prepared."
            ask_user = True
            due_on = reminder
            basis = (basis or "unverified").rstrip(".") + (
                f". Operational reminder {UNVERIFIED_REMINDER_DAYS} calendar days after receipt, not a statutory deadline."
            )
        else:
            bucket = "waiting"
            action = "wait for the broker" if reply_class == "acknowledged" else "wait for a reply"
            if not verified and rung == 0:
                due_on = reminder
                if basis and "Operational reminder" not in basis:
                    basis = basis.rstrip(".") + (
                        f". Operational reminder {UNVERIFIED_REMINDER_DAYS} calendar days after receipt, not a statutory deadline."
                    )
    else:
        bucket, action, ask_user = "needs_you", "ask the user what to do next", True

    public = {
        "case_id": row.get("case_id"),
        "person_id": row.get("person_id"),
        "person_label": _PERSON_LABEL.get(row.get("relationship") or "self", "Household member"),
        "broker": _scrub_broker(row.get("broker") or "Unknown broker"),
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
        "link_verdict": (
            row.get("link_verdict")
            if (bucket == "needs_you" or reply_class in ("verify_link", "use_form"))
            else None
        ),
    }
    # Status shown for a removal claim stays claimed_removed even before the row is saved,
    # unless a recheck has already confirmed the listing gone or reopened it.
    if reply_class == "removed" and status not in ("gone", "reopened"):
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
    if person.get("deceased"):
        raise ValueError(
            "person is marked deceased; living-person opt-outs, CA DROP, and state privacy requests "
            "do not apply (use each broker's own memorial or executor process instead)"
        )
    if not person.get("active", 1):
        raise ValueError("person is inactive")
    if person.get("consent_basis") not in CONSENT_OK:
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
    """Resolve reply-to inbox with the same precedence as ryd.resolve_filing()."""
    auth = None
    if _table(con, "filing_authority"):
        auth = con.execute(
            "SELECT mode, inbox FROM filing_authority WHERE person_id = ? AND revoked_at_utc IS NULL "
            "ORDER BY id DESC LIMIT 1",
            (person_id,),
        ).fetchone()
    if auth and (auth[1] or "").strip():
        return str(auth[1]).strip()
    mode = str(auth[0]) if auth and auth[0] else None
    if mode is None:
        prow = con.execute(
            "SELECT relationship, consent_basis FROM person WHERE id = ?", (person_id,)
        ).fetchone()
        if prow is not None:
            rel = prow[0] or "self"
            consent = prow[1] or ""
            if consent == "self" or rel == "self":
                mode = "self"
            elif consent == "authorized_agent" and rel not in _FAMILY:
                mode = "authorized_agent"
            else:
                mode = "household_inbox"
    if mode == "authorized_agent":
        return None
    row = con.execute(
        "SELECT value FROM identifier WHERE person_id = ? AND kind = 'email' ORDER BY id LIMIT 1",
        (person_id,),
    ).fetchone()
    if row and (row[0] or "").strip():
        return str(row[0]).strip()
    if mode == "guardian":
        primary = con.execute(
            "SELECT id FROM person WHERE relationship = 'self' ORDER BY id LIMIT 1"
        ).fetchone()
        if primary:
            if _table(con, "filing_authority"):
                pauth = con.execute(
                    "SELECT inbox FROM filing_authority WHERE person_id = ? AND revoked_at_utc IS NULL "
                    "ORDER BY id DESC LIMIT 1",
                    (int(primary[0]),),
                ).fetchone()
                if pauth and (pauth[0] or "").strip():
                    return str(pauth[0]).strip()
            prow = con.execute(
                "SELECT value FROM identifier WHERE person_id = ? AND kind = 'email' ORDER BY id LIMIT 1",
                (int(primary[0]),),
            ).fetchone()
            if prow and (prow[0] or "").strip():
                return str(prow[0]).strip()
    return None


def _broker(con: Any, broker_id: int) -> dict[str, Any]:
    row = con.execute("SELECT * FROM broker WHERE id = ?", (broker_id,)).fetchone()
    if row is None:
        raise ValueError(f"no broker {broker_id}")
    return dict(row)


def _listing(
    con: Any, listing_id: int | None, person_id: int, broker_id: int | None = None
) -> dict[str, Any] | None:
    if not listing_id:
        return None
    row = con.execute("SELECT * FROM listing WHERE id = ?", (listing_id,)).fetchone()
    if row is None or int(row["person_id"]) != int(person_id):
        raise ValueError("listing is not on this person's ledger")
    if broker_id is not None and row["broker_id"] is not None and int(row["broker_id"]) != int(broker_id):
        raise ValueError("listing belongs to a different broker")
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
        "relationship": person.get("relationship") or "self",
        "broker_id": broker["id"],
        "broker": broker["name"],
        "listing_id": listing["id"] if listing else None,
        "listing_url": listing["url"] if listing else None,
        "optout_url": broker.get("optout_url"),
        "name": person["legal_name"],
        "country": (person.get("residency_country") or "US").upper(),
        "region": (req.get("region") if req else None) or person.get("residency_region") or "",
        "timezone": person.get("timezone") or "UTC",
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
        "controller_covered": bool(req and not req.get("universal") and req.get("selection_reason") == "state_pack"),
        "pack_id": req.get("pack_id") if req else None,
        "pack_version": req.get("pack_version") if req else None,
        "rights": rights,
        "extended": bool(req and req.get("extended_on")),
        "attested_region": _attested_region(con, person["id"]),
        "sender": (req.get("sender") if req else None) or _filing_sender(con, person),
        "last_recheck": _last_recheck(con, case),
        "link_verdict": _latest_link_verdict(con, int(case["id"])),
    }


def summarize_link_verdict(links: list[dict[str, Any]]) -> str | None:
    """Privacy-safe summary of link checks (no URLs, no hostnames) for dashboard and recap."""
    if not links:
        return None
    safe = [lk for lk in links if lk.get("ok_to_open")]
    unsafe = [lk for lk in links if not lk.get("ok_to_open")]
    if safe and not unsafe:
        return "verified broker link"
    if safe and unsafe:
        return "mixed links: open only the broker-domain link"
    reasons = " ".join(str(lk.get("reason") or "").lower() for lk in unsafe)
    if all("no broker domain on file" in str(lk.get("reason") or "").lower() for lk in unsafe):
        return "do not open link yet - no broker domain on file"
    if "shortener" in reasons:
        return "do not open link - URL shortener"
    if "plaintext" in reasons or "http://" in reasons:
        return "do not open link - insecure http link"
    if "credential" in reasons:
        return "do not open link - embedded credentials"
    return "do not open link - host does not match broker"


def _broker_reply_has_verdict(con: Any) -> bool:
    if not _table(con, "broker_reply"):
        return False
    return any(r[1] == "link_verdict" for r in con.execute("PRAGMA table_info(broker_reply)"))


def _latest_link_verdict(con: Any, case_id: int) -> str | None:
    if not _broker_reply_has_verdict(con):
        return None
    row = con.execute(
        "SELECT link_verdict FROM broker_reply WHERE case_id = ? ORDER BY id DESC LIMIT 1",
        (case_id,),
    ).fetchone()
    return str(row[0]) if row and row[0] else None


def _last_recheck(con: Any, case: dict[str, Any]) -> dict[str, str] | None:
    """The latest recorded recheck for this case's person, broker and listing, or None."""
    row = con.execute(
        "SELECT result, occurred_at_utc FROM action_log WHERE action = 'recheck' AND person_id = ? "
        "AND broker_id = ? AND listing_id IS ? ORDER BY id DESC LIMIT 1",
        (case["person_id"], case["broker_id"], case.get("listing_id")),
    ).fetchone()
    if row is None or not row[0]:
        return None
    return {"on": str(row[1])[:10], "outcome": str(row[0]).split(":", 1)[0]}


def _context_from_request(con: Any, req: dict[str, Any]) -> dict[str, Any]:
    person = dict(con.execute("SELECT * FROM person WHERE id = ?", (req["person_id"],)).fetchone())
    broker = _broker(con, int(req["broker_id"]))
    if not person.get("active", 1) or person.get("consent_basis") not in CONSENT_OK or not person.get("intake_complete", 0):
        raise ValueError("skip")
    return {
        "case_id": None,
        "request_id": req["id"],
        "person_id": person["id"],
        "relationship": person.get("relationship") or "self",
        "broker_id": broker["id"],
        "broker": broker["name"],
        "listing_id": None,
        "listing_url": None,
        "optout_url": broker.get("optout_url"),
        "name": person["legal_name"],
        "country": (person.get("residency_country") or "US").upper(),
        "region": req.get("region") or "",
        "timezone": person.get("timezone") or "UTC",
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
        "controller_covered": bool(not req.get("universal") and req.get("selection_reason") == "state_pack"),
        "pack_id": req.get("pack_id"),
        "pack_version": req.get("pack_version"),
        "rights": json.loads(req["rights"]) if req.get("rights") else ["delete", "opt_out"],
        "extended": bool(req.get("extended_on")),
        "attested_region": _attested_region(con, person["id"]),
        "sender": req.get("sender") or "self",
        "last_recheck": None,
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
            if _table(con, "privacy_request"):
                closed_row = con.execute(
                    "SELECT closed_on FROM privacy_request WHERE id = ?",
                    (int(case["privacy_request_id"]),),
                ).fetchone()
                if closed_row is not None and closed_row[0]:
                    continue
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


# Mirrors ryd.FAMILY and ryd.default_filing_mode: family files as the person (household inbox).
_FAMILY = ("spouse", "partner", "child", "parent")
_PERSON_LABEL = {
    "self": "You",
    "spouse": "Spouse",
    "partner": "Partner",
    "child": "Child",
    "parent": "Parent",
    "other": "Household member",
}


def _filing_sender(con: Any, person: dict[str, Any]) -> str:
    """Letter sender for a case with no linked request: the person's current record-filer note
    (MODE_TO_SENDER), else the same default law-request uses for this roster entry."""
    laws = _laws()
    if _table(con, "filing_authority"):
        row = con.execute(
            "SELECT mode FROM filing_authority WHERE person_id = ? AND revoked_at_utc IS NULL "
            "ORDER BY id DESC LIMIT 1",
            (person["id"],),
        ).fetchone()
        if row and row[0] in laws.MODE_TO_SENDER:
            return laws.MODE_TO_SENDER[row[0]]
    consent = person.get("consent_basis") or "self"
    rel = person.get("relationship") or "self"
    if consent == "self" or rel == "self":
        return "self"
    if consent == "authorized_agent" and rel not in _FAMILY:
        return laws.CONSENT_TO_SENDER["authorized_agent"]
    return "household"


def _table(con: Any, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _item_key(item: dict[str, Any]) -> tuple[Any, ...]:
    """One order for queue rows, so repeated `next` prints the same list."""
    return (item.get("due_on") or "9999", (item.get("broker") or "").lower(), item.get("case_id") or 0,
            item.get("request_id") or 0, item.get("listing_id") or 0)


def _person_tz(con: Any, person_id: int | None) -> str | None:
    if person_id is None or not _table(con, "person"):
        return None
    row = con.execute("SELECT timezone FROM person WHERE id = ?", (person_id,)).fetchone()
    return str(row[0]) if row and row[0] else None


def build_queue(con: Any, *, today: date | None = None, person_id: int | None = None) -> dict[str, Any]:
    """Privacy-safe what's-next groups. Does not write and does not include draft text."""
    as_of = today if today is not None else person_today(_person_tz(con, person_id))
    groups = {key: [] for key in BUCKETS}
    if not _table(con, "broker_case"):
        return {"as_of": as_of.isoformat(), "counts": {k: 0 for k in BUCKETS}, "groups": groups, "items": []}
    items = []
    for row in _load_rows(con, person_id):
        row_today = today if today is not None else person_today(row.get("timezone"))
        public = plan_case(row, row_today)["public"]
        groups[public["bucket"]].append(public)
        items.append(public)
    for key in BUCKETS:
        groups[key].sort(key=_item_key)
    return {
        "as_of": as_of.isoformat(),
        "counts": {key: len(groups[key]) for key in BUCKETS},
        "groups": groups,
        "items": sorted(items, key=_item_key),
    }


def _log(con: Any, row: dict[str, Any], action: str, result: str, evidence: str | None, when: str) -> None:
    tz = row.get("timezone")
    if not tz and row.get("person_id") is not None:
        tz = _person_tz(con, int(row["person_id"]))
    when_local = local_iso(when, tz)
    con.execute(
        "INSERT INTO action_log (person_id, listing_id, broker_id, actor, action, channel, "
        "request_id, result, evidence_path, listing_url, occurred_at_utc, occurred_at_local) "
        "VALUES (?, ?, ?, 'agent', ?, 'email', NULL, ?, ?, ?, ?, ?)",
        (row["person_id"], row.get("listing_id"), row["broker_id"], action, result,
         evidence, row.get("listing_url"), when, when_local),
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


def begin_write(con: Any) -> None:
    """Take the write lock before a check-then-insert (same helper as ryd.py)."""
    if not con.in_transaction:
        con.execute("BEGIN IMMEDIATE")


def _exactly_one_listing(con: Any, person_id: int, broker_id: int) -> dict[str, Any] | None:
    """The person's only listing at this broker, or None when there are zero or several.

    Several pages at one broker (a people profile and a property page) must not be guessed.
    """
    rows = con.execute(
        "SELECT * FROM listing WHERE person_id = ? AND broker_id = ? ORDER BY id",
        (person_id, broker_id),
    ).fetchall()
    if len(rows) != 1:
        return None
    return dict(rows[0])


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
    bind_sole_listing: bool = False,
) -> dict[str, Any]:
    """Record that an opt-out or letter was sent and no reply has arrived.

    ``bind_sole_listing`` is for the documented ``reply --filed`` command, which names
    the person and broker but not a listing. The only recorded page for that broker is
    tied to the case. Callers that pass ``listing_id`` already chose the page.
    """
    begin_write(con)
    today = today or default_today()
    check_not_future(parse_day(received_on), "received date", today)
    received = parse_day(received_on).isoformat()
    person = _person(con, person_id)
    broker = _broker(con, broker_id)
    named_listing_id = listing_id
    listing = _listing(con, listing_id, person_id, broker_id)
    if bind_sole_listing and listing is None:
        sole = _exactly_one_listing(con, person_id, broker_id)
        if sole is not None:
            listing = sole
            listing_id = int(sole["id"])
    req = _request(con, request_id)
    if req and int(req["person_id"]) != int(person_id):
        raise ValueError("privacy request is for a different person")
    if req and int(req["broker_id"]) != int(broker_id):
        raise ValueError("privacy request is for a different broker")
    if req and req.get("kind") != "request":
        raise ValueError("privacy request must be an original request, not an appeal")
    if req and req.get("closed_on"):
        raise ValueError("privacy request is already closed")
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
    # A filing that did not name a page still continues the open listing-less case,
    # including when the sole page above is being attached to it for the first time.
    if existing is None and named_listing_id is None:
        existing = con.execute(
            "SELECT * FROM broker_case WHERE person_id = ? AND broker_id = ? AND listing_id IS NULL "
            "AND status != 'gone' ORDER BY id DESC LIMIT 1",
            (person_id, broker_id),
        ).fetchone()
    when = utc_iso() if today == default_today() else f"{today.isoformat()}T12:00:00Z"
    if listing and listing.get("status") == "found":
        _set_listing(con, int(listing["id"]), "filed", when)
    base = {
        "person_id": person_id,
        "relationship": person.get("relationship") or "self",
        "broker_id": broker_id,
        "broker": broker["name"],
        "listing_id": listing["id"] if listing else None,
        "listing_url": listing["url"] if listing else None,
        "optout_url": broker.get("optout_url"),
        "name": person["legal_name"],
        "country": (person.get("residency_country") or "US").upper(),
        "region": (req.get("region") if req else None) or person.get("residency_region") or "",
        "inbox": (req.get("inbox") if req else None) or _inbox(con, person_id),
        "reply_class": None,
        "status": "waiting",
        "silence_rung": 0,
        "received_on": received,
        "wait_anchor": received,
        "rights": rights or (json.loads(req["rights"]) if req and req.get("rights") else ["delete", "opt_out"]),
        "extended": bool(req and req.get("extended_on")),
        "universal": bool(req and req.get("universal")),
        "controller_covered": bool(req and not req.get("universal") and req.get("selection_reason") == "state_pack"),
        "pack_id": req.get("pack_id") if req else None,
        "pack_version": req.get("pack_version") if req else None,
        "attested_region": _attested_region(con, person_id),
        "recheck_due_on": None,
        "sender": (req.get("sender") if req else None) or _filing_sender(con, person),
    }
    fields = _deadline_fields(base, today)
    base.update(fields)
    if existing:
        case_id = int(existing["id"])
        target_lid = existing["listing_id"] or base["listing_id"]
        # A new filing starts the case over: clear the old reply, rung, recheck date and drafts,
        # update requested rights and request link, and replace the legal response clock.
        con.execute(
            "UPDATE broker_case SET received_on = ?, wait_anchor = ?, due_on = ?, due_basis = ?, "
            "due_verified = ?, wait_days = ?, wait_day_type = ?, wait_cite = ?, rights_json = ?, "
            "listing_id = COALESCE(listing_id, ?), "
            "privacy_request_id = COALESCE(?, privacy_request_id), status = 'waiting', reply_class = NULL, "
            "silence_rung = 0, recheck_due_on = NULL, draft_kind = NULL, draft_status = NULL, "
            "draft_text = NULL, draft_sha256 = NULL, appeal_sent_on = NULL, updated_at_utc = ? WHERE id = ?",
            (received, received, fields["due_on"], fields["due_basis"], fields["due_verified"],
             fields["wait_days"], fields["wait_day_type"], fields["wait_cite"], json.dumps(base["rights"]),
             base["listing_id"], request_id, when, case_id),
        )
        # Close the old case's response, verify, relist, and escalation clocks (including bare listing_id IS NULL
        # clocks when bind_sole_listing just attached a listing for the first time).
        con.execute(
            "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? "
            "AND (listing_id IS ? OR listing_id IS ?) "
            "AND kind IN ('legal_response', 'site_window', 'verify_email', 'relist_90d') "
            "AND status IN ('open', 'overdue') "
            "AND id NOT IN (SELECT clock_id FROM privacy_request_clock)",
            (person_id, broker_id, existing["listing_id"], target_lid),
        )
        base["listing_id"] = target_lid
        if fields["due_on"] and fields["due_verified"]:
            _insert_clock(con, {**base, "listing_id": target_lid},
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
        if base.get("listing_id"):
            con.execute(
                "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? AND listing_id = ? "
                "AND kind IN ('verify_email', 'relist_90d') AND status IN ('open', 'overdue')",
                (person_id, broker_id, base["listing_id"]),
            )
        if fields["due_on"] and fields["due_verified"]:
            _insert_clock(con, base, "legal_response", fields["due_basis"], received, fields["due_on"],
                          "Opened from a filed opt-out. " + fields["due_basis"])
    base["case_id"] = case_id
    if base.get("listing_id"):
        _set_listing(con, base["listing_id"], "filed", when)
        con.execute(
            "UPDATE leftover SET open = 0, updated_at_utc = ? WHERE listing_id = ? AND open = 1",
            (when, base["listing_id"]),
        )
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
        if int(row["broker_id"]) != int(broker_id) and broker_id:
            raise ValueError("case belongs to a different broker")
        if listing_id is not None and row["listing_id"] is not None and int(row["listing_id"]) != int(listing_id):
            raise ValueError("case belongs to a different listing")
        if (request_id is not None and row["privacy_request_id"] is not None
                and int(row["privacy_request_id"]) != int(request_id)):
            raise ValueError("case belongs to a different privacy request")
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
    bind_sole_listing: bool = False,
) -> dict[str, Any]:
    if not (text or "").strip():
        raise ValueError("reply text is empty")
    begin_write(con)
    today = today or local_today()
    person = _person(con, person_id)
    broker = _broker(con, broker_id)
    listing = _listing(con, listing_id, person_id, broker_id)
    req = _request(con, request_id)
    if req and int(req["person_id"]) != int(person_id):
        raise ValueError("privacy request is for a different person")
    if req and int(req["broker_id"]) != int(broker_id):
        raise ValueError("privacy request is for a different broker")
    if req and req.get("kind") != "request":
        raise ValueError("privacy request must be an original request, not an appeal")
    if req and req.get("closed_on"):
        raise ValueError("privacy request is already closed")
    when = f"{today.isoformat()}T12:00:00Z"
    if received_on:
        check_not_future(parse_day(received_on), "received date", today)
    existing = _find_open_case(
        con, case_id=case_id, person_id=person_id, broker_id=broker_id,
        listing_id=listing_id, request_id=request_id,
    )
    if listing is None and existing and existing.get("listing_id"):
        listing = _listing(con, int(existing["listing_id"]), person_id, broker_id)
    elif bind_sole_listing and listing is None and existing is None:
        sole = _exactly_one_listing(con, person_id, broker_id)
        if sole is not None:
            listing = sole
            listing_id = int(sole["id"])
    if req is None and existing and existing.get("privacy_request_id"):
        req = _request(con, int(existing["privacy_request_id"]))
    result = classify(text)
    status = status_for(result)
    allowed_urls = [broker.get("optout_url") or "", (listing or {}).get("url") or ""]
    links = check_links(text, allowed_urls)
    clean_from = _clean_domain(from_domain)
    allowed_hosts = {h for u in allowed_urls if (h := _host(u)) and _valid_host(h)}
    sender_mismatch = bool(
        clean_from
        and allowed_hosts
        and result["reply_class"] != "bounced"
        and not any(clean_from == known or clean_from.endswith("." + known) for known in allowed_hosts)
    )
    sender_warn = (
        f"Sender domain ({display_safe(clean_from, 80)}) does not match the broker domain on the case; "
        "verify the sender before acting or opening links."
        if sender_mismatch
        else ""
    )
    region = (req.get("region") if req else None) or person.get("residency_region") or ""
    attested_region = _attested_region(con, person_id)
    country = (person.get("residency_country") or "US").upper()
    covered = bool(req and not req.get("universal") and req.get("selection_reason") == "state_pack")
    req_universal = bool(req and req.get("universal"))
    req_pack_id = req.get("pack_id") if req else None
    req_pack_ver = req.get("pack_version") if req else None
    if existing:
        # Only the latest reply can be repeated, and only while the case still holds the state
        # that reply produced. After a recheck, re-file or another reply, the same template is news.
        latest = con.execute(
            "SELECT reply_class, also_json, evidence_sha256, evidence_path FROM broker_reply "
            "WHERE case_id = ? ORDER BY id DESC LIMIT 1",
            (int(existing["id"]),),
        ).fetchone()
        seen = None
        if latest is not None and latest["evidence_sha256"] == sha256_text(text):
            produced = status_for({
                "reply_class": latest["reply_class"],
                "also_matched": json.loads(latest["also_json"] or "[]"),
                "removal_in_id_sentence": result.get("removal_in_id_sentence", False),
            })
            if existing["status"] == produced and existing.get("reply_class") == latest["reply_class"]:
                seen = latest
        corrected = bool(received_on) and parse_day(received_on).isoformat() != (existing.get("received_on") or "")
        if seen is not None and not corrected:
            # Same message again: nothing new to record, so no new rows and no
            # rewritten evidence file. An explicit, different received_on is a
            # correction and is recorded.
            dup_received = existing.get("received_on") or (req.get("received_on") if req else None)
            dup_appeal_ok, _dup_why = appeal_available(
                region, _iso_date(dup_received), today,
                _attested_for({"country": country, "region": region, "attested_region": attested_region}),
                country=country, controller_covered=covered,
                universal=req_universal, pack_id=req_pack_id, pack_version=req_pack_ver,
            )
            dup_guide = guidance_for(result, links, appeal=dup_appeal_ok)
            if sender_warn:
                dup_guide.append(sender_warn)
            public = plan_case(_context_from_case(con, existing), today)["public"]
            public["case_id"] = int(existing["id"])
            return {
                "case_id": int(existing["id"]),
                "reply_class": result["reply_class"],
                "status": existing["status"],
                "matched_phrases": result["matched_phrases"],
                "also_matched": result["also_matched"],
                "explanation": result["explanation"],
                "guidance": dup_guide,
                "links": links,
                "evidence_path": seen["evidence_path"],
                "next": public,
                "ask_user": result["reply_class"] == "unknown" or sender_mismatch or public["ask_user"],
                "note": "already recorded",
            }
    evidence = _save_evidence(workspace, text, today)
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
    appeal_ok, _why = appeal_available(
        region, _iso_date(received), today,
        _attested_for({"country": country, "region": region, "attested_region": attested_region}),
        country=country, controller_covered=covered,
        universal=req_universal, pack_id=req_pack_id, pack_version=req_pack_ver,
    )
    guide = guidance_for(result, links, appeal=appeal_ok)
    if sender_warn:
        guide.append(sender_warn)
    recheck_due = None
    if status == "claimed_removed":
        recheck_due = (today + timedelta(days=RECHECK_DAYS)).isoformat()
        if keep_state:
            recheck_due = existing.get("recheck_due_on") or recheck_due
    ctx = {
        "person_id": person_id,
        "relationship": person.get("relationship") or "self",
        "broker_id": broker_id,
        "broker": broker["name"],
        "listing_id": (listing or {}).get("id") or (existing.get("listing_id") if existing else None),
        "listing_url": (listing or {}).get("url"),
        "optout_url": broker.get("optout_url"),
        "name": person["legal_name"],
        "country": country,
        "region": (req.get("region") if req else None) or person.get("residency_region") or "",
        "inbox": (req.get("inbox") if req else None) or _inbox(con, person_id),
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
        "controller_covered": covered,
        "pack_id": req.get("pack_id") if req else None,
        "pack_version": req.get("pack_version") if req else None,
        "attested_region": _attested_region(con, person_id),
        "recheck_due_on": recheck_due,
        "sender": (req.get("sender") if req else None) or _filing_sender(con, person),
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
            # Keep the claim and its recheck date; still record any newly attached receipt/listing/request.
            con.execute(
                "UPDATE broker_case SET received_on = COALESCE(?, received_on), "
                "listing_id = COALESCE(listing_id, ?), privacy_request_id = COALESCE(privacy_request_id, ?), "
                "updated_at_utc = ? WHERE id = ?",
                (received, ctx["listing_id"], request_id, when, case_pk),
            )
        else:
            # A new classified reply is new information: any draft written for the old state is dropped.
            new_anchor = (
                received
                if (received and int(existing.get("silence_rung") or 0) == 0)
                else (existing.get("wait_anchor") or received)
            )
            con.execute(
                "UPDATE broker_case SET reply_class = ?, status = ?, received_on = COALESCE(?, received_on), "
                "listing_id = COALESCE(listing_id, ?), privacy_request_id = COALESCE(privacy_request_id, ?), "
                "recheck_due_on = ?, due_on = ?, due_basis = ?, due_verified = ?, "
                "wait_days = COALESCE(wait_days, ?), wait_day_type = COALESCE(wait_day_type, ?), "
                "wait_cite = COALESCE(wait_cite, ?), wait_anchor = ?, "
                "draft_kind = NULL, draft_status = NULL, draft_text = NULL, draft_sha256 = NULL, "
                "updated_at_utc = ? WHERE id = ?",
                (result["reply_class"], status, received, ctx["listing_id"], request_id, recheck_due,
                 fields["due_on"], fields["due_basis"], fields["due_verified"], fields["wait_days"],
                 fields["wait_day_type"], fields["wait_cite"], new_anchor, when, case_pk),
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
    link_verdict = summarize_link_verdict(links)
    if _broker_reply_has_verdict(con):
        con.execute(
            "INSERT INTO broker_reply (case_id, reply_class, matched_json, also_json, evidence_sha256, "
            "evidence_path, from_domain, link_verdict, received_at_utc, explanation) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (case_pk, result["reply_class"], json.dumps(result["matched_phrases"]),
             json.dumps(result["also_matched"]), sha256_text(text), evidence, clean_from or None,
             link_verdict, when, result["explanation"]),
        )
    else:
        con.execute(
            "INSERT INTO broker_reply (case_id, reply_class, matched_json, also_json, evidence_sha256, "
            "evidence_path, from_domain, received_at_utc, explanation) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (case_pk, result["reply_class"], json.dumps(result["matched_phrases"]),
             json.dumps(result["also_matched"]), sha256_text(text), evidence, clean_from or None,
             when, result["explanation"]),
        )
    ctx["case_id"] = case_pk
    ctx["listing_url"] = (listing or {}).get("url")
    _log(con, ctx, "classify_reply", result["reply_class"], evidence, when)
    # Never flip the public listing to gone from a reply, but keep non-gone status in sync.
    if ctx.get("listing_id") and not keep_state:
        rcls = result["reply_class"]
        cur_lstat = (listing or {}).get("status")
        has_verify_also = any(m["reply_class"] == "verify_link" for m in result.get("also_matched") or [])
        if rcls == "verify_link" or (status == "needs_you" and has_verify_also and rcls not in ("needs_id", "refused", "bounced")):
            _set_listing(con, ctx["listing_id"], "pending_verify", when)
        elif rcls in ("needs_id", "refused", "bounced"):
            _set_listing(con, ctx["listing_id"], "blocked", when)
        elif cur_lstat in ("found", "pending_verify", "blocked"):
            _set_listing(con, ctx["listing_id"], "filed", when)
        elif cur_lstat == "leftover":
            has_open_left = con.execute(
                "SELECT 1 FROM leftover WHERE listing_id = ? AND open = 1 LIMIT 1",
                (ctx["listing_id"],),
            ).fetchone()
            if has_open_left is None:
                _set_listing(con, ctx["listing_id"], "filed", when)
    public = plan_case({**ctx, "status": status, "recheck_due_on": recheck_due,
                        "wait_days": fields["wait_days"], "wait_day_type": fields["wait_day_type"],
                        "wait_cite": fields["wait_cite"], "link_verdict": link_verdict}, today)["public"]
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
        "ask_user": result["reply_class"] == "unknown" or sender_mismatch or public["ask_user"],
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
    begin_write(con)
    today = today or local_today()
    case = con.execute("SELECT * FROM broker_case WHERE id = ?", (case_id,)).fetchone()
    if case is None:
        raise ValueError(f"no case {case_id}")
    case = dict(case)
    person = _person(con, int(case["person_id"]))
    when = f"{today.isoformat()}T12:00:00Z"
    ctx = _context_from_case(con, case)
    previous = case["status"]
    lid = case.get("listing_id")
    close_null_clocks = False
    if lid is not None:
        other_bare = con.execute(
            "SELECT 1 FROM broker_case WHERE person_id = ? AND broker_id = ? "
            "AND listing_id IS NULL AND status != 'gone' AND id != ? LIMIT 1",
            (case["person_id"], case["broker_id"], case_id),
        ).fetchone()
        close_null_clocks = other_bare is None
    if outcome == "missing":
        new_status = "gone"
        _set_listing(con, lid, "gone", when)
        if close_null_clocks:
            con.execute(
                "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? "
                "AND (listing_id = ? OR listing_id IS NULL) "
                "AND status IN ('open', 'overdue') AND kind != 'relist_90d' "
                "AND id NOT IN (SELECT clock_id FROM privacy_request_clock)",
                (case["person_id"], case["broker_id"], lid),
            )
        else:
            con.execute(
                "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? AND listing_id IS ? "
                "AND status IN ('open', 'overdue') AND kind != 'relist_90d' "
                "AND id NOT IN (SELECT clock_id FROM privacy_request_clock)",
                (case["person_id"], case["broker_id"], lid),
            )
        watching = con.execute(
            "SELECT 1 FROM clock WHERE person_id = ? AND broker_id = ? AND listing_id IS ? "
            "AND kind = 'relist_90d' AND status IN ('open', 'overdue')",
            (case["person_id"], case["broker_id"], lid),
        ).fetchone()
        if previous == "gone" and watching:
            pass  # a repeat check of a listing already confirmed gone keeps its one watch
        else:
            if close_null_clocks:
                con.execute(
                    "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? "
                    "AND (listing_id = ? OR listing_id IS NULL) "
                    "AND kind = 'relist_90d' AND status IN ('open', 'overdue')",
                    (case["person_id"], case["broker_id"], lid),
                )
            else:
                con.execute(
                    "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? AND listing_id IS ? "
                    "AND kind = 'relist_90d' AND status IN ('open', 'overdue')",
                    (case["person_id"], case["broker_id"], lid),
                )
            due = (today + timedelta(days=RELIST_DAYS)).isoformat()
            _insert_clock(
                con, ctx, "relist_90d", "playbook re-list watch", today.isoformat(), due,
                "Playbook re-list watch, 90 calendar days. Not a statutory deadline.",
            )
        if lid:
            con.execute(
                "UPDATE leftover SET open = 0, updated_at_utc = ? WHERE listing_id = ? AND open = 1",
                (when, lid),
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
        if close_null_clocks:
            con.execute(
                "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? "
                "AND (listing_id = ? OR listing_id IS NULL) "
                "AND kind = 'relist_90d' AND status IN ('open', 'overdue')",
                (case["person_id"], case["broker_id"], lid),
            )
        else:
            con.execute(
                "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? AND listing_id IS ? "
                "AND kind = 'relist_90d' AND status IN ('open', 'overdue')",
                (case["person_id"], case["broker_id"], lid),
            )
        if lid:
            _set_listing(con, lid, "leftover", when)
            open_left = con.execute(
                "SELECT id FROM leftover WHERE listing_id = ? AND open = 1", (lid,)
            ).fetchone()
            if open_left is None:
                con.execute(
                    "INSERT INTO leftover (listing_id, why, next_step, open, updated_at_utc) "
                    "VALUES (?, ?, ?, 1, ?)",
                    (lid, "listing still present on recheck",
                     "review and file again if it is still this person", when),
                )
    if case.get("draft_status") == "sent":
        # Preserve sent draft history (e.g. a sent appeal) so recheck does not look like a refusal.
        con.execute(
            "UPDATE broker_case SET status = ?, updated_at_utc = ? WHERE id = ?",
            (new_status, when, case_id),
        )
    else:
        con.execute(
            "UPDATE broker_case SET status = ?, updated_at_utc = ?, draft_kind = NULL, "
            "draft_status = NULL, draft_text = NULL, draft_sha256 = NULL WHERE id = ?",
            (new_status, when, case_id),
        )
        ctx["draft_kind"] = None
        ctx["draft_status"] = None
        ctx["draft_text"] = None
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
        "listing_status": _listing_status(con, lid),
    }


def _listing_status(con: Any, listing_id: int | None) -> str | None:
    if not listing_id:
        return None
    row = con.execute("SELECT status FROM listing WHERE id = ?", (listing_id,)).fetchone()
    return row[0] if row else None


def _render_file(name: str, mapping: dict[str, str]) -> str:
    # Strip dashes from the template source only: a name such as "Smith--Jones" or a URL is data.
    body = strip_dashes((TEMPLATES / name).read_text(encoding="utf-8"))
    return Template(body).safe_substitute(mapping).strip() + "\n"


RIGHT_CLAUSES = {
    "delete": "delete the personal information you publish about {s}",
    "opt_out": "stop selling or sharing the personal information you hold about {s}",
    "access": "give {to} a copy of the personal information you hold about {s}",
    "correct": "correct the personal information you hold about {s}",
    "portability": "give {to} a portable copy of the personal information you hold about {s}",
}


def _rights_phrase(rights: list[str], subject: str, to: str = "me") -> str:
    clauses = [RIGHT_CLAUSES[r].format(s=subject, to=to) for r in RIGHT_CLAUSES if r in rights]
    clauses = clauses or [RIGHT_CLAUSES["delete"].format(s=subject, to=to)]
    return clauses[0] if len(clauses) == 1 else ", ".join(clauses[:-1]) + " and " + clauses[-1]


def _window_phrase(kind: str, row: dict[str, Any]) -> str:
    """The response period in the letter's own words. The internal basis stays in the queue."""
    if kind == "final_notice":
        after = row.get("wait_anchor")
        return "the response period I allowed after my follow-up" + (f" of {after}" if after else "")
    began = f" that began on {row['received_on']}" if row.get("received_on") else ""
    if row.get("extended"):
        return f"the extended response period{_extended_total(row)}{began}"
    days, day_type = row.get("wait_days"), row.get("wait_day_type")
    if days:
        unit = "business-day" if day_type == "business" else "day"
        cite = f" ({row['wait_cite']})" if row.get("wait_cite") else ""
        return f"the {days}-{unit} response period{cite}{began}"
    return f"the response period{began}"


def _extended_total(row: dict[str, Any]) -> str:
    """' (N days in total)' from the request's pack response plus extension, or '' if unknown."""
    laws = _laws()
    pack = laws.load_packs().get(row.get("pack_id") or "")
    clocks = (pack or {}).get("clocks") or {}
    resp, ext = clocks.get("response"), clocks.get("extension")
    if not pack or pack.get("pack_id") == laws.UNIVERSAL_ID or not resp or not ext:
        return ""
    if resp["day_type"] == ext["day_type"]:
        unit = "business days" if resp["day_type"] == "business" else "days"
        return f" ({resp['days'] + ext['days']} {unit} in total)"
    first = "business days" if resp["day_type"] == "business" else "days"
    second = "business days" if ext["day_type"] == "business" else "days"
    return f" ({resp['days']} {first} plus {ext['days']} {second})"


def sender_voice(row: dict[str, Any]) -> dict[str, str]:
    """Who a reply letter speaks as, for every rung (follow-up, final notice, regulator).

    Keys: subject ("me" / "my child Name" / "Name"), possessive, identity_line, signoff, and
    ``to`` (who receives a copy). Any renderer of these letters must take its identity from here.
    """
    name = row.get("name") or "the person"
    sender = row.get("sender") or "self"
    if sender == "parent":
        return {"subject": f"my child {name}", "possessive": f"my child {name}'s",
                "identity_line": "I am the parent or legal guardian of the person this record is about.",
                "signoff": f"On behalf of {name}", "to": "the person"}
    if sender == "agent":
        return {"subject": name, "possessive": f"{name}'s",
                "identity_line": "I am the authorized agent of the person this record is about.",
                "signoff": f"On behalf of {name}", "to": "the person"}
    return {"subject": "me", "possessive": "my", "identity_line": "I am the person this record is about.",
            "signoff": name, "to": "me"}


def render_draft(kind: str, row: dict[str, Any], basis: str, today: date | None = None) -> str:
    listing = row.get("listing_url") or "the listing recorded in the local ledger"
    received = row.get("received_on") or "the date recorded in the local ledger"
    name = row.get("name") or "the person"
    voice = sender_voice(row)
    rights = list(row.get("rights") or ["delete"])
    mapping: dict[str, Any] = {
        "broker": row.get("broker") or "the broker",
        "name": name,
        "received_on": received,
        "basis": basis or "deadline unverified",
        "listing": listing,
        "country": (row.get("country") or "US").upper(),
        "region": row.get("region") or "",
        "listing_line": f"\nListing: {row['listing_url']}" if row.get("listing_url") else "",
        "rights": rights,
        "rights_phrase": _rights_phrase(rights, voice["subject"], voice["to"]),
        "identity_line": voice["identity_line"],
        "signoff": voice["signoff"],
        "possessive": voice["possessive"],
        "window": _window_phrase(kind, row),
        # Regulator letter: only facts the ledger holds; everything else becomes a bracketed fill-in.
        "listing_url": row.get("listing_url") or "",
        "recheck_on": _present_recheck_on(row),
        "pack_id": row.get("pack_id") or "",
        "universal": bool(row.get("universal")),
        "controller_covered": bool(row.get("controller_covered")),
        "received_date": _iso_date(row.get("received_on")),
        "today": today,
    }
    if kind == "follow_up":
        body = _render_file("follow-up.md", mapping)
    elif kind == "final_notice":
        body = _render_file("final-notice.md", mapping)
    elif kind == "regulator":
        body = _render_regulator(mapping)
    elif kind == "appeal":
        body = _render_appeal(row, basis, today or local_today())
    else:
        raise ValueError(f"unknown draft {kind}")
    return body if body.endswith("\n") else body + "\n"


def _present_recheck_on(row: dict[str, Any]) -> str:
    """Date of the last recorded recheck when it found the listing still present, else ''."""
    last = row.get("last_recheck") or {}
    return last.get("on") or "" if last.get("outcome") == "present" else ""


_US_TERRITORIES = frozenset({"PR", "GU", "VI", "AS", "MP"})


def _state_basis_line(
    region: str,
    pack_id: str,
    *,
    universal: bool = False,
    controller_covered: bool = False,
    received_on: date | None = None,
    today: date | None = None,
) -> str | None:
    """Legal-basis bullet naming the person's state law and its response clock, from the
    request's pack or the region's pack. None when voluntary, narrow+uncovered, stale,
    not yet effective, or no current state pack is known."""
    if universal:
        return None
    laws = _laws()
    region = laws.normalize_region(region)
    if region not in laws.US_REGIONS:
        return None
    packs = laws.load_packs()
    pack = None
    for pid in (pack_id, f"us-{region.lower()}"):
        cand = packs.get(pid) if pid and pid != laws.UNIVERSAL_ID else None
        if cand is None:
            continue
        seen_ids: set[str] = set()
        while cand and cand.get("status") == "superseded":
            cid = cand.get("pack_id") or ""
            nxt = cand.get("superseded_by")
            if not nxt or nxt == laws.UNIVERSAL_ID or nxt in seen_ids:
                cand = None
                break
            seen_ids.add(cid)
            cand = packs.get(nxt)
            if cand and (cand.get("jurisdiction") or {}).get("region") != region:
                cand = None
                break
        if cand and cand.get("status") == "current" and (cand.get("jurisdiction") or {}).get("region") == region:
            pack = cand
            break
    if pack is None or not pack["clocks"].get("response"):
        return None
    if (pack.get("applicability") or {}).get("narrow") and not controller_covered:
        return None
    eff = (pack.get("law") or {}).get("effective_date")
    if received_on is not None and eff:
        try:
            if received_on < laws.parse_date(eff):
                return None
        except ValueError:
            return None
    if today is not None and laws.is_stale(pack, today):
        return None
    resp, ext = pack["clocks"]["response"], pack["clocks"].get("extension")
    unit = "business days" if resp["day_type"] == "business" else "days"
    line = (f"- {laws.US_REGIONS[region]} resident: the {pack['law']['name']} ({pack['law']['citation']}). "
            f"Response clock {resp['days']} {unit}")
    if ext:
        ext_unit = "business days" if ext["day_type"] == "business" else "days"
        line += f" (+{ext['days']} {ext_unit} with notice)"
    return line + "."


_LEGAL_BASIS_RE = re.compile(
    r"Legal basis \(keep the lines that apply, delete the rest\):\n((?:(?:- |  ).*\n?)+)"
)


_EU_EEA = frozenset({
    "AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IS",
    "IE", "IT", "LV", "LI", "LT", "LU", "MT", "NL", "NO", "PL", "PT", "RO", "SK", "SI",
    "ES", "SE", "EU", "EEA",
})


def _select_legal_basis(
    letter: str,
    region: str,
    state_line: str | None = None,
    country: str = "US",
    *,
    universal: bool = False,
) -> str:
    """Keep the legal-basis bullet for the person's country/region, else list them all.

    ``state_line`` (the person's state law from its pack) replaces the generic "Other US" bullet.
    """
    match = _LEGAL_BASIS_RE.search(letter)
    if not match:
        return letter
    bullets: list[str] = []
    for line in match.group(1).splitlines():
        if line.startswith("- "):
            bullets.append(line)
        elif bullets:
            bullets[-1] += "\n" + line
    laws = _laws()
    region = laws.normalize_region(region)
    raw_cc = (country or "US").strip()
    cc = raw_cc.upper() if raw_cc.isascii() else ""
    chosen: list[str] = []
    if cc == "US":
        if universal:
            chosen = [b for b in bullets if b.startswith("- Other US")]
        elif region == "CA":
            chosen = [b for b in bullets if b.startswith("- California")]
        elif region in laws.US_REGIONS:
            chosen = [state_line] if state_line else [b for b in bullets if b.startswith("- Other US")]
        elif region in _US_TERRITORIES:
            chosen = [b for b in bullets if b.startswith("- Other US")]
    elif cc in ("GB", "UK"):
        chosen = [b for b in bullets if b.startswith("- UK")]
    elif cc in _EU_EEA:
        chosen = [b for b in bullets if b.startswith("- EU")]
    elif cc:
        chosen = [b for b in bullets if b.startswith("- Elsewhere")]
    if chosen:
        replacement = "Legal basis:\n" + "\n".join(chosen) + "\n"
    else:
        replacement = (
            "Legal basis, by where the person lives:\n" + "\n".join(bullets) + "\n"
        )
    return letter[: match.start()] + replacement + letter[match.end():]


def draft_note(kind: str, basis: str) -> str | None:
    """Approval note shown above every draft. It is never part of the letter."""
    if kind not in ("follow_up", "final_notice", "regulator", "appeal"):
        return None
    fill = "Fill the bracketed lines before sending. " if kind == "regulator" else ""
    return (f"{NOT_LEGAL}\n\nDo not send this unless the person approves it. {fill}"
            f"Basis: {basis or 'deadline unverified'}")


def _render_regulator(mapping: dict[str, Any]) -> str:
    source = (TEMPLATES / "regulator-complaint.md").read_text(encoding="utf-8")
    # Keep the letter, drop the playbook commentary above the subject line.
    idx = source.find("Subject:")
    letter = source[idx:] if idx >= 0 else source
    # The letter ends at the closing code fence; the footer after it is playbook.
    open_fence = letter.find("```text")
    close_fence = letter.rfind("```")
    if open_fence >= 0 and close_fence > open_fence:
        letter = letter[:close_fence]
    letter = letter.replace("```text", "").replace("```", "")
    # Strip dashes from the template source first; values (names, URLs, dates, pack cites) go in after.
    letter = strip_dashes(letter)
    rights = list(mapping.get("rights") or ["delete"])
    if "delete" in rights:
        # Same sender identity as the follow-up and final notice (sender_voice).
        letter = letter.replace(
            "deletion of my personal information",
            f"deletion of {mapping['possessive']} personal information",
        )
    else:
        letter = letter.replace("Failure to delete personal information:", "Failure to honor privacy request:")
        letter = letter.replace(
            "I requested deletion of my personal information from [broker].",
            f"I asked [broker] to {mapping['rights_phrase']}.",
        )
        letter = letter.replace(
            "Please require deletion of the public listing and of the underlying record\n"
            "they sell, share, or license, and confirm in writing.",
            f"Please require [broker] to {mapping['rights_phrase']} and confirm in writing.",
        )
    letter = letter.replace("I am the person this record is about.", mapping["identity_line"])
    letter = letter.replace("Regards,\n[name as listed]", f"Regards,\n{mapping['signoff']}")
    region = mapping.get("region", "")
    country = (mapping.get("country") or "US").upper()
    universal = bool(mapping.get("universal"))
    state_line = (
        _state_basis_line(
            region,
            mapping.get("pack_id", ""),
            universal=universal,
            controller_covered=bool(mapping.get("controller_covered")),
            received_on=mapping.get("received_date"),
            today=mapping.get("today"),
        )
        if country == "US"
        else None
    )
    letter = _select_legal_basis(letter, region, state_line, country=country, universal=universal)
    url = mapping.get("listing_url") or ""
    recheck_on = mapping.get("recheck_on") or ""
    # "Still live" is stated only from a recorded recheck of a known URL; otherwise the person fills it.
    if url and recheck_on:
        live = f"The public listing was still live on {recheck_on}, when it was last checked."
        recheck_line = f"{recheck_on}, the listing was still shown."
    else:
        live = "[What the public listing shows now, and the date you last checked it.]"
        recheck_line = "[date of your last check and what it shows]"
    letter = re.sub(r"The public\s+listing is still live after the response window\.", live, letter)
    letter = letter.replace("[broker], [listing URL]",
                            f"{mapping['broker']}, {url}" if url else mapping["broker"])
    letter = re.sub(r"\[phone last 4 / street[^\]]*\]", "[phone last 4 or street, only if the listing shows it]", letter)
    replacements = {
        "[broker]": mapping["broker"],
        "[listing URL]": url or "[listing URL]",
        "[exactly as shown]": mapping["name"],
        "[url]": url or "[listing URL]",
        "[city, region]": "[city and region as the listing shows them]",
        "[date, request id, mailbox used]": "[date and form used]",
        "[date, or \"broker never sent a link\"]": "[date verified, or broker never sent a link]",
        "[date, destination, message-id]": "[date and where it was sent]",
        "[date, what is still shown]": recheck_line,
        "[name as listed]": mapping["name"],
        "[state AG consumer-privacy unit / DPA / attorney]": "[the regulator or attorney you are writing to]",
    }
    for old, new in replacements.items():
        letter = letter.replace(old, new)
    letter = re.sub(r"\n{3,}", "\n\n", letter).strip()
    return letter + "\n"


def _render_appeal(row: dict[str, Any], basis: str, today: date) -> str:
    laws = _laws()
    if row.get("universal"):
        raise ValueError("voluntary request has no statutory appeal")
    rec_day = _iso_date(row.get("received_on"))
    if rec_day is None:
        raise ValueError("record a valid YYYY-MM-DD receipt date before drafting an appeal")
    packs = laws.load_packs()
    attested = _attested_for(row)
    sel = laws.select_pack(
        packs, row.get("region") or "", on=rec_day,
        today=today, attested=attested, controller_covered=bool(row.get("controller_covered")),
    )
    if sel.universal or not sel.pack["clocks"]["appeal"].get("available"):
        raise ValueError("no statutory appeal in the selected pack")
    pack_id, pack_ver = row.get("pack_id"), row.get("pack_version")
    if pack_id and (sel.pack.get("pack_id") != pack_id or sel.pack.get("pack_version") != pack_ver):
        raise ValueError(f"request used {pack_id}@{pack_ver}, loaded pack is {sel.pack_ref}")
    if not (row.get("inbox") or "").strip():
        raise ValueError(NEEDS_REPLY_ADDRESS)
    _tid, text = laws.render_appeal(
        sel.pack, sel.region, controller=row.get("broker") or "the broker",
        name=row.get("name") or "the person", received_on=rec_day.isoformat(),
        sender=row.get("sender") or "self", reply_to=row.get("inbox"),
    )
    # The law templates carry no dashes; stripping the rendered text would mangle the name.
    return text


def _materialize(con: Any, row: dict[str, Any], today: date, when: str) -> dict[str, Any]:
    if row.get("case_id"):
        return row
    deadline = statutory_deadline(
        region=row.get("region") or "",
        country=(row.get("country") or "US").upper(),
        received_on=_iso_date(row.get("received_on")),
        today=today,
        attested=_attested_for(row),
        rights=list(row.get("rights") or []),
        extended=bool(row.get("extended")),
        universal=bool(row.get("universal")),
        controller_covered=bool(row.get("controller_covered")),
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


def _prepare_next_inner(
    con: Any, *, today: date | None, person_id: int | None, preview: bool,
) -> dict[str, Any]:
    as_of = today if today is not None else person_today(_person_tz(con, person_id))
    when = f"{as_of.isoformat()}T12:00:00Z"
    if not _table(con, "broker_case"):
        raise ValueError("ledger has no broker_case table; run init or a write command so the schema migrates")
    prepared = []
    for row in _load_rows(con, person_id):
        row_today = today if today is not None else person_today(row.get("timezone"))
        row_when = f"{row_today.isoformat()}T12:00:00Z"
        had_case_id = row.get("case_id") is not None
        plan = plan_case(row, row_today)
        kind = plan["draft_kind"]
        if kind:
            row = _materialize(con, row, row_today, row_when)
            case_id = int(row["case_id"])
            dl = plan["deadline"]
            if dl.get("days") and not row.get("wait_days"):
                row = dict(row)
                row["wait_days"] = dl.get("days")
                row["wait_day_type"] = dl.get("day_type")
                row["wait_cite"] = dl.get("cite")
                con.execute(
                    "UPDATE broker_case SET wait_days = COALESCE(wait_days, ?), "
                    "wait_day_type = COALESCE(wait_day_type, ?), wait_cite = COALESCE(wait_cite, ?), "
                    "updated_at_utc = ? WHERE id = ?",
                    (dl.get("days"), dl.get("day_type"), dl.get("cite"), row_when, case_id),
                )
            fresh = render_draft(kind, row, plan["public"]["due_basis"] or "", row_today)
            current = con.execute(
                "SELECT draft_kind, draft_status, draft_text, draft_sha256 FROM broker_case WHERE id = ?",
                (case_id,),
            ).fetchone()
            if (current and current["draft_status"] == "awaiting_approval" and current["draft_kind"] == kind
                    and current["draft_text"] == fresh and sha256_text(current["draft_text"]) == current["draft_sha256"]):
                text = current["draft_text"]
            else:
                text = fresh
                con.execute(
                    "UPDATE broker_case SET draft_kind = ?, draft_status = 'awaiting_approval', "
                    "draft_text = ?, draft_sha256 = ?, updated_at_utc = ? WHERE id = ?",
                    (kind, text, sha256_text(text), row_when, case_id),
                )
                _log(con, row, "draft_prepared", kind, None, row_when)
            plan["public"]["draft_text"] = text
            plan["public"]["draft_note"] = draft_note(kind, plan["public"]["due_basis"] or "")
            plan["public"]["draft_status"] = "awaiting_approval"
        plan["public"]["case_id"] = row.get("case_id") if (not preview or had_case_id) else None
        prepared.append(plan["public"])
    groups = {key: [] for key in BUCKETS}
    for item in prepared:
        groups[item["bucket"]].append(item)
    for key in BUCKETS:
        groups[key].sort(key=_item_key)
    overdue_clocks = 0
    if _table(con, "clock"):
        sql = (
            "SELECT COUNT(*) FROM clock WHERE status IN ('open', 'overdue') "
            "AND due_at_utc IS NOT NULL AND julianday(due_at_utc) IS NOT NULL "
            "AND julianday(due_at_utc) < julianday(?)"
        )
        args: list[Any] = [when]
        if person_id is not None:
            sql += " AND person_id = ?"
            args.append(person_id)
        overdue_clocks = int(con.execute(sql, args).fetchone()[0])
    return {
        "as_of": as_of.isoformat(),
        "overdue_clocks": overdue_clocks,
        "counts": {key: len(groups[key]) for key in BUCKETS},
        "groups": groups,
        "items": sorted(prepared, key=_item_key),
        "sent": False,
        "note": "Nothing was sent. Drafts are awaiting the person's approval.",
    }


def prepare_next(
    con: Any, *, today: date | None = None, person_id: int | None = None, persist: bool = True,
) -> dict[str, Any]:
    """Compute the queue, store any draft as awaiting approval, and do not send it.

    With persist=False (a preview as of another date) nothing is written: the same
    work runs inside a savepoint that is rolled back, so the queue and draft text
    are returned but no case, draft or action_log row survives.
    """
    if not persist:
        con.execute("SAVEPOINT next_preview")
        try:
            return _prepare_next_inner(con, today=today, person_id=person_id, preview=True)
        finally:
            con.execute("ROLLBACK TO next_preview")
            con.execute("RELEASE next_preview")
    begin_write(con)
    return _prepare_next_inner(con, today=today, person_id=person_id, preview=False)


def mark_sent(con: Any, *, case_id: int, today: date | None = None, step: str | None = None) -> dict[str, Any]:
    """Record that the person sent the current draft. This program does not send it."""
    begin_write(con)
    today = today or local_today()
    case = con.execute("SELECT * FROM broker_case WHERE id = ?", (case_id,)).fetchone()
    if case is None:
        raise ValueError(f"no case {case_id}")
    case = dict(case)
    if case.get("status") in ("gone", "reopened"):
        raise ValueError(f"case {case_id} is {case['status']}; run next before marking sent")
    if case.get("draft_status") != "awaiting_approval" or not case.get("draft_kind"):
        raise ValueError("no draft is awaiting approval on this case")
    if step and step != case["draft_kind"]:
        raise ValueError(f"awaiting {case['draft_kind']}, not {step}")
    if not case.get("draft_text") or sha256_text(case["draft_text"]) != case.get("draft_sha256"):
        raise ValueError("the stored draft no longer matches its recorded hash; run next to prepare it again")
    _person(con, int(case["person_id"]))
    kind = case["draft_kind"]
    when = f"{today.isoformat()}T12:00:00Z"
    ctx = _context_from_case(con, case)
    rec_day = _iso_date(ctx.get("received_on"))
    if rec_day is not None and today < rec_day:
        raise ValueError(
            f"sent date {today.isoformat()} is before receipt date {rec_day.isoformat()}"
        )
    current_plan = plan_case(ctx, today)
    if kind in ("follow_up", "final_notice") and ctx.get("extended") and current_plan["deadline"]["verified"]:
        dl_due = _iso_date(current_plan["deadline"]["due_on"])
        stored_due = _iso_date(case.get("due_on"))
        if dl_due is not None and (stored_due is None or dl_due > stored_due) and today <= dl_due:
            raise ValueError(
                f"response deadline was extended to {dl_due.isoformat()}; run next before marking sent"
            )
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
    # An earlier open or overdue wait is superseded by this send; leaving it open makes a permanent overdue row.
    done_sql = (
        "UPDATE clock SET status = 'done' WHERE person_id = ? AND broker_id = ? "
        "AND kind IN ('site_window', 'legal_response') AND status IN ('open', 'overdue') "
        # A privacy request's statutory clock is closed only by `law-event closed`, never by a send.
        "AND id NOT IN (SELECT clock_id FROM privacy_request_clock)"
    )
    done_args: list[Any] = [ctx["person_id"], ctx["broker_id"]]
    if ctx.get("listing_id"):
        done_sql += " AND (listing_id = ? OR listing_id IS NULL)"
        done_args.append(ctx["listing_id"])
    else:
        done_sql += " AND listing_id IS NULL"  # a listing-less case must not close another listing's clocks
    con.execute(done_sql, done_args)
    w_days = case.get("wait_days") or current_plan["deadline"].get("days")
    w_type = case.get("wait_day_type") or current_plan["deadline"].get("day_type")
    w_cite = case.get("wait_cite") or current_plan["deadline"].get("cite")
    if kind != "appeal" and rung >= 3:
        basis = REGULATOR_SENT_BASIS
    elif kind != "appeal" and w_days and w_type:
        due_on = escalation_due(today, int(w_days), w_type).isoformat()
        basis = (
            f"operational escalation, {w_days} {w_type} days from {anchor}"
            + (f" ({w_cite})" if w_cite else "")
            + ". Whether the statute requires another period is unverified."
        )
        _insert_clock(con, ctx, "site_window", basis, anchor, due_on,
                      "Escalation wait after the person sent a draft. Not an extra statutory period.")
    elif kind == "appeal":
        due_on, basis = appeal_reminder(
            ctx.get("region") or "", rec_day, today, _attested_for(ctx),
            country=ctx.get("country") or "US",
            controller_covered=bool(ctx.get("controller_covered")),
            universal=bool(ctx.get("universal")),
            pack_id=ctx.get("pack_id"),
            pack_version=ctx.get("pack_version"),
        )
    con.execute(
        "UPDATE broker_case SET draft_status = 'sent', silence_rung = ?, wait_anchor = ?, "
        "wait_days = COALESCE(wait_days, ?), wait_day_type = COALESCE(wait_day_type, ?), "
        "wait_cite = COALESCE(wait_cite, ?), due_on = ?, due_basis = ?, due_verified = ?, updated_at_utc = ?, "
        "appeal_sent_on = CASE WHEN ? = 'appeal' THEN ? ELSE appeal_sent_on END WHERE id = ?",
        (rung, anchor, w_days, w_type, w_cite, due_on, basis, verified, when, kind, anchor, case_id),
    )
    _log(con, ctx, "mark_sent", f"{kind} sha256={case['draft_sha256']}", None, when)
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
        f"explanation: {display_safe(out.get('explanation', ''), 200)}",
    ]
    if out.get("note"):
        lines.append(f"note: {out['note']}")
    if out.get("matched_phrases"):
        lines.append("matched: " + display_safe("; ".join(out["matched_phrases"]), 200))
    for row in out.get("also_matched") or []:
        lines.append(f"also matched: {display_safe(row['reply_class'], 40)} ({display_safe(row['phrase'])})")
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
        f"{counts['overdue']} overdue case{'s' if counts['overdue'] != 1 else ''}, {counts['gone']} confirmed gone."
    )
    if queue.get("overdue_clocks"):
        n = queue["overdue_clocks"]
        lines.append(f"{n} past-due clock{'s' if n != 1 else ''} in the ledger (see ryd.py recap).")
    person_ids = {
        row.get("person_id")
        for row in (queue.get("items") or [])
        if row.get("person_id") is not None
    }
    multi_person = len(person_ids) > 1
    for key in BUCKETS:
        rows = queue["groups"][key]
        lines.append(f"{BUCKET_LABEL[key]} ({len(rows)})")
        if not rows:
            lines.append("  (none)")
            continue
        for row in rows:
            ident = f"case {row['case_id']}" if row.get("case_id") else "case (not saved yet)"
            who = (
                f" [person {row['person_id']} {row.get('person_label') or 'Household member'}]"
                if multi_person and row.get("person_id") is not None
                else ""
            )
            due = f", due {row['due_on']} ({row['due_in']})" if row.get("due_on") else ""
            verified = ""
            if row.get("due_basis"):
                verified = ", verified" if row.get("due_verified") else ", unverified"
            lines.append(f"  {ident}{who} {row['broker']}: {row['action']}{due}{verified}")
            if row.get("link_verdict"):
                lines.append(f"    link check: {row['link_verdict']}")
            if row.get("due_basis"):
                lines.append(f"    basis: {row['due_basis']}")
            if row.get("draft_text"):
                if row.get("draft_note"):
                    lines.append("    note, not part of the letter:")
                    for note_line in row["draft_note"].splitlines():
                        lines.append(f"    {note_line}" if note_line else "")
                lines.append("    draft awaiting approval:")
                for draft_line in row["draft_text"].rstrip().splitlines():
                    lines.append(f"    {draft_line}")
    lines.append("Notify the user only for Needs you and Overdue.")
    lines.append("Record a send with mark-sent. This command does not send mail.")
    return "\n".join(lines) + "\n"


def public_queue(queue: dict[str, Any]) -> dict[str, Any]:
    """Drop draft bodies before a chat card or recap sees the queue."""
    def scrub(item: dict[str, Any]) -> dict[str, Any]:
        keep = {k: v for k, v in item.items() if k not in ("draft_text", "draft_note", "draft_status")}
        return keep
    groups = {key: [scrub(row) for row in queue["groups"][key]] for key in BUCKETS if key in queue["groups"]}
    return {
        "as_of": queue.get("as_of"),
        "counts": queue.get("counts") or {k: 0 for k in BUCKETS},
        "groups": groups,
        "items": [scrub(row) for row in queue.get("items") or []],
    }
