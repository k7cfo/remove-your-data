-- SPDX-License-Identifier: Apache-2.0
-- Copyright 2026 Nick Newsom (@k7cfo) — https://github.com/k7cfo/remove-your-data
-- remove-your-data legal log
-- Source of truth for a household takedown workspace. Never commit this DB.

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS person (
  id INTEGER PRIMARY KEY,
  legal_name TEXT NOT NULL,
  residency_country TEXT NOT NULL,
  residency_region TEXT,
  timezone TEXT NOT NULL DEFAULT 'UTC',
  cadence_hours INTEGER NOT NULL DEFAULT 168,
  anonymity_mode TEXT NOT NULL DEFAULT 'dedicated'
    CHECK (anonymity_mode IN ('dedicated', 'personal', 'max')),
  household_scope INTEGER NOT NULL DEFAULT 0,
  relationship TEXT NOT NULL DEFAULT 'self',
  consent_basis TEXT NOT NULL DEFAULT 'self',
  active INTEGER NOT NULL DEFAULT 1,
  drop_filed INTEGER NOT NULL DEFAULT 0,
  intake_complete INTEGER NOT NULL DEFAULT 0,
  deceased INTEGER NOT NULL DEFAULT 0,
  created_at_utc TEXT NOT NULL,
  notes TEXT
);

CREATE TABLE IF NOT EXISTS identifier (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES person(id),
  kind TEXT NOT NULL,
  value TEXT NOT NULL,
  normalized TEXT NOT NULL,
  scan INTEGER NOT NULL DEFAULT 1,
  notes TEXT,
  UNIQUE (person_id, kind, normalized)
);

CREATE TABLE IF NOT EXISTS config (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS broker (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  family TEXT,
  optout_url TEXT,
  channel TEXT,
  operator_region TEXT NOT NULL DEFAULT 'UNKNOWN'
    CHECK (operator_region IN ('NA', 'SA', 'EU', 'AF', 'AS', 'OC', 'UNKNOWN')),
  notes TEXT
);

CREATE TABLE IF NOT EXISTS listing (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES person(id),
  broker_id INTEGER REFERENCES broker(id),
  url TEXT NOT NULL,
  found_via TEXT,
  pii_shown TEXT,
  status TEXT NOT NULL DEFAULT 'found'
    CHECK (status IN (
      'found', 'filed', 'pending_verify', 'pending_drop',
      'gone', 'leftover', 'blocked'
    )),
  email_used TEXT,
  request_id TEXT,
  created_at_utc TEXT NOT NULL,
  updated_at_utc TEXT NOT NULL,
  UNIQUE (person_id, url)
);

-- Recording time, not an inferred discovery/removal date. Triggers also cover
-- agents writing workspace SQL directly. Keep action_log as the legal evidence.
CREATE TABLE IF NOT EXISTS listing_status_event (
  id INTEGER PRIMARY KEY,
  listing_id INTEGER NOT NULL REFERENCES listing(id),
  status TEXT NOT NULL
    CHECK (status IN (
      'found', 'filed', 'pending_verify', 'pending_drop',
      'gone', 'leftover', 'blocked'
    )),
  occurred_at_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_listing_event
  ON listing_status_event(listing_id, occurred_at_utc, id);

CREATE TRIGGER IF NOT EXISTS listing_status_insert
AFTER INSERT ON listing
BEGIN
  INSERT INTO listing_status_event (listing_id, status, occurred_at_utc)
  VALUES (NEW.id, NEW.status, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
END;

CREATE TRIGGER IF NOT EXISTS listing_status_update
AFTER UPDATE OF status ON listing
WHEN NEW.status != OLD.status
BEGIN
  INSERT INTO listing_status_event (listing_id, status, occurred_at_utc)
  VALUES (NEW.id, NEW.status, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
END;

CREATE TABLE IF NOT EXISTS action_log (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES person(id),
  listing_id INTEGER REFERENCES listing(id),
  broker_id INTEGER REFERENCES broker(id),
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  channel TEXT,
  request_id TEXT,
  result TEXT,
  evidence_path TEXT,
  listing_url TEXT,
  occurred_at_utc TEXT NOT NULL,
  occurred_at_local TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clock (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES person(id),
  listing_id INTEGER REFERENCES listing(id),
  broker_id INTEGER REFERENCES broker(id),
  kind TEXT NOT NULL
    CHECK (kind IN (
      'verify_email', 'site_window', 'legal_response',
      'drop_45d', 'drop_90d', 'rescan', 'relist_90d'
    )),
  legal_basis TEXT,
  started_at_utc TEXT NOT NULL,
  due_at_utc TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open'
    CHECK (status IN ('open', 'done', 'overdue', 'waived')),
  notes TEXT
);

CREATE TABLE IF NOT EXISTS email_event (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES person(id),
  listing_id INTEGER REFERENCES listing(id),
  mailbox TEXT NOT NULL,
  from_domain TEXT,
  subject TEXT,
  received_at_utc TEXT,
  had_code_or_link INTEGER NOT NULL DEFAULT 0,
  handled INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS leftover (
  id INTEGER PRIMARY KEY,
  listing_id INTEGER NOT NULL REFERENCES listing(id),
  why TEXT NOT NULL,
  next_step TEXT NOT NULL,
  open INTEGER NOT NULL DEFAULT 1,
  updated_at_utc TEXT NOT NULL
);

-- US state law packs (laws/packs). A request row keeps the exact text sent and
-- the pack version used, so a later pack update never rewrites history.
CREATE TABLE IF NOT EXISTS residency_attestation (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES person(id),
  country TEXT NOT NULL DEFAULT 'US',
  region TEXT NOT NULL,
  attested_by TEXT NOT NULL
    CHECK (attested_by IN ('self', 'parent_of_minor', 'authorized_agent')),
  statement TEXT NOT NULL,
  attested_on TEXT NOT NULL,
  created_at_utc TEXT NOT NULL,
  revoked_at_utc TEXT
);

-- Optional note of who files for a person, and how (ryd.py record-filer). Nothing requires a row:
-- family members default to household_inbox (the person's own request, in their name, from their
-- own inbox, so verify/OTP links land there). relationship / consent_basis are inferred from the
-- roster, never asked for. Not authorized-agent filing.
CREATE TABLE IF NOT EXISTS filing_authority (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES person(id),
  mode TEXT NOT NULL
    CHECK (mode IN ('self', 'household_inbox', 'guardian', 'authorized_agent')),
  filer TEXT NOT NULL,
  relationship TEXT NOT NULL
    CHECK (relationship IN ('self', 'spouse_partner', 'parent_of_minor',
                            'adult_family_member', 'other_adult')),
  consent_basis TEXT NOT NULL
    CHECK (consent_basis IN ('self', 'subject_consent', 'parent_or_guardian_of_minor')),
  consent_note TEXT,
  inbox TEXT,
  created_at_utc TEXT NOT NULL,
  revoked_at_utc TEXT
);

CREATE TABLE IF NOT EXISTS privacy_request (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES person(id),
  broker_id INTEGER NOT NULL REFERENCES broker(id),
  attestation_id INTEGER REFERENCES residency_attestation(id),
  kind TEXT NOT NULL DEFAULT 'request' CHECK (kind IN ('request', 'appeal')),
  parent_request_id INTEGER REFERENCES privacy_request(id),
  region TEXT NOT NULL,
  pack_id TEXT NOT NULL,
  pack_version TEXT NOT NULL,
  law_version TEXT,
  universal INTEGER NOT NULL,
  selection_reason TEXT NOT NULL,
  rights TEXT NOT NULL,
  sender TEXT NOT NULL,
  filing_mode TEXT,
  filing_authority_id INTEGER REFERENCES filing_authority(id),
  inbox TEXT,
  template_id TEXT NOT NULL,
  rendered_text TEXT NOT NULL,
  rendered_sha256 TEXT NOT NULL,
  assumptions TEXT NOT NULL,
  created_at_utc TEXT NOT NULL,
  received_on TEXT,
  extended_on TEXT,
  closed_on TEXT
);

CREATE TABLE IF NOT EXISTS privacy_request_clock (
  request_id INTEGER NOT NULL REFERENCES privacy_request(id),
  clock_id INTEGER NOT NULL REFERENCES clock(id),
  role TEXT NOT NULL,
  PRIMARY KEY (request_id, clock_id)
);

-- One opt-out or privacy request the reply loop is tracking. Listing status stays
-- on the public-page vocabulary. A broker's "removed" is claimed_removed here
-- until a fresh recheck sets status to gone.
CREATE TABLE IF NOT EXISTS broker_case (
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES person(id),
  broker_id INTEGER NOT NULL REFERENCES broker(id),
  listing_id INTEGER REFERENCES listing(id),
  privacy_request_id INTEGER REFERENCES privacy_request(id),
  reply_class TEXT
    CHECK (reply_class IS NULL OR reply_class IN (
      'removed', 'no_record', 'needs_id', 'use_form', 'verify_link',
      'needs_more_info', 'bounced', 'acknowledged', 'refused', 'unknown'
    )),
  status TEXT NOT NULL DEFAULT 'waiting'
    CHECK (status IN ('waiting', 'needs_you', 'claimed_removed', 'gone', 'reopened')),
  silence_rung INTEGER NOT NULL DEFAULT 0
    CHECK (silence_rung >= 0 AND silence_rung <= 3),
  received_on TEXT,
  wait_anchor TEXT,
  due_on TEXT,
  due_basis TEXT,
  due_verified INTEGER NOT NULL DEFAULT 0,
  wait_days INTEGER,
  wait_day_type TEXT,
  wait_cite TEXT,
  rights_json TEXT,
  recheck_due_on TEXT,
  draft_kind TEXT
    CHECK (draft_kind IS NULL OR draft_kind IN (
      'follow_up', 'final_notice', 'regulator', 'appeal'
    )),
  draft_status TEXT
    CHECK (draft_status IS NULL OR draft_status IN ('awaiting_approval', 'sent')),
  draft_text TEXT,
  draft_sha256 TEXT,
  appeal_sent_on TEXT,
  created_at_utc TEXT NOT NULL,
  updated_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS broker_reply (
  id INTEGER PRIMARY KEY,
  case_id INTEGER NOT NULL REFERENCES broker_case(id),
  reply_class TEXT NOT NULL,
  matched_json TEXT NOT NULL,
  also_json TEXT NOT NULL,
  evidence_sha256 TEXT NOT NULL,
  evidence_path TEXT,
  from_domain TEXT,
  link_verdict TEXT,
  received_at_utc TEXT NOT NULL,
  explanation TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_broker_case_person ON broker_case(person_id, status);
CREATE INDEX IF NOT EXISTS idx_broker_case_request ON broker_case(privacy_request_id);
CREATE INDEX IF NOT EXISTS idx_broker_reply_case ON broker_reply(case_id);

CREATE INDEX IF NOT EXISTS idx_listing_status ON listing(person_id, status);
CREATE INDEX IF NOT EXISTS idx_clock_due ON clock(status, due_at_utc);
CREATE INDEX IF NOT EXISTS idx_action_when ON action_log(occurred_at_utc);
CREATE INDEX IF NOT EXISTS idx_clock_person ON clock(person_id, due_at_utc);
CREATE INDEX IF NOT EXISTS idx_email_event_person ON email_event(person_id, received_at_utc);
CREATE INDEX IF NOT EXISTS idx_action_person ON action_log(person_id, occurred_at_utc);
CREATE INDEX IF NOT EXISTS idx_leftover_open ON leftover(listing_id) WHERE open = 1;
CREATE INDEX IF NOT EXISTS idx_ident_person ON identifier(person_id, kind);
CREATE INDEX IF NOT EXISTS idx_filing_authority_person ON filing_authority(person_id);
CREATE INDEX IF NOT EXISTS idx_privacy_request_person ON privacy_request(person_id, broker_id);

CREATE VIEW IF NOT EXISTS v_evidence_chronology AS
SELECT
  a.id AS action_log_id,
  a.occurred_at_utc,
  a.occurred_at_local,
  a.actor,
  p.legal_name AS person,
  b.name AS broker,
  a.listing_url,
  a.action,
  a.channel,
  a.request_id,
  a.result,
  a.evidence_path,
  a.person_id
FROM action_log a
JOIN person p ON p.id = a.person_id
LEFT JOIN broker b ON b.id = a.broker_id;

CREATE VIEW IF NOT EXISTS v_open_clocks AS
SELECT
  c.id,
  p.legal_name AS person,
  c.kind,
  c.legal_basis,
  c.due_at_utc,
  c.status,
  l.url AS listing_url,
  b.name AS broker,
  c.notes,
  c.person_id,
  c.listing_id,
  c.started_at_utc,
  -- julianday() reads Z and +/-HH:MM offsets as instants, and an explicit overdue status stays overdue even on an unparseable date.
  CASE
    WHEN julianday(c.due_at_utc) IS NOT NULL THEN (julianday(c.due_at_utc) <= julianday('now'))
    WHEN c.status = 'overdue' THEN 1
    ELSE 0
  END AS is_overdue
FROM clock c
JOIN person p ON p.id = c.person_id
LEFT JOIN listing l ON l.id = c.listing_id
LEFT JOIN broker b ON b.id = COALESCE(c.broker_id, l.broker_id)
WHERE c.status IN ('open', 'overdue')
ORDER BY COALESCE(julianday(c.due_at_utc), 1e18) ASC, c.due_at_utc ASC;
