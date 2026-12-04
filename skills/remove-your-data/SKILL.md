---
name: remove-your-data
license: Apache-2.0
description: >
  Remove a person's personal information from people-search sites and data
  brokers worldwide without paying deletion services. Use when the user wants
  to delete their data, opt out of data brokers, file California DROP, exercise
  GDPR / UK GDPR erasure, take down Spokeo Whitepages Radaris BeenVerified
  TruePeopleSearch listings, stop using Incogni DeleteMe Optery, run a
  recurring privacy takedown, or make data removal anonymous. First run MUST
  ask intake questions one at a time. If they live in California, use CA DROP first.
---

# remove-your-data (harness stub)

You found this file because the host scans `skills/*/SKILL.md`.

The playbook is the **repository root**:

1. Read [`../../AGENTS.md`](../../AGENTS.md)
2. Read [`../../SKILL.md`](../../SKILL.md) and follow it
3. Load `../../references/`, `../../scripts/`, `../../templates/`, `../../laws/` from the repo root

Session start: once a workspace exists, run `python3 scripts/ryd.py recap --workspace "$WORKSPACE"` first, every session and after any context loss (a first session has none yet: do root `SKILL.md` §0 (capabilities) then §1 intake). Present results in chat as the card from `ryd.py report --image`, not as a dashboard link.

Reply loop (full steps in root `SKILL.md` section 7b): classify broker mail with `ryd.py reply`, read `ryd.py next` for Needs you / Waiting on broker / Overdue / Confirmed gone, and run `ryd.py recheck` before calling a listing gone. A weekly run calls `ryd.py next` and notifies the person only when something needs them. Use a spare email alias, share only what the form requires, and never send government ID or payment information unless the person decides to. Drafts wait for approval; `ryd.py mark-sent` records a send. This program does not send mail. Not legal advice.

Author: Nick Newsom (@k7cfo). Apache-2.0; keep `NOTICE` with any copy.

Do not invent a process from this stub.
