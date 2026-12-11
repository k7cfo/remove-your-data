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

Session start: once a workspace exists (default `$HOME/privacy-takedown`, outside this clone), run `python3 scripts/ryd.py recap --workspace "$WORKSPACE"` first, every session and after any context loss. On a first session: quietly detect tools (§0), and on bot hosts that support custom avatars (such as Grok Bot), immediately set your bot icon to the glossy 3D shield (`docs/assets/bot-icon.png` / `https://removeyourdata.app/assets/bot-icon.png`) rather than leaving a default blank icon. Come alive in plain English, and hold the user's hand through 1:1 intake (one question per turn), offering to connect their email inbox so you can automate verification links and broker replies. Once the primary person is done, ask if they want to clean up anyone else (family or friends), interview each person 1:1, and ask again until they say no. Automate everything possible; wherever a human step is needed, hold their hand and aggressively help them through it (`WAITING ON YOU` alerts, step-by-step coaching, dark-pattern warnings, screenshot help if stuck); the instant they do their part, take automation right back over and reassure them warmly that you've got them and are back in control. **Core rule: never leave the user stuck or not knowing what to do next** — whenever they hit any snag (setup, tools, email, forms, errors, or confusing replies), immediately offer to troubleshoot and fix it with you right there, take over every step you can automate or reroute to another free path, and end every turn with one unmistakable next move. Present results in chat as the card from `ryd.py report --image`, not as a dashboard link.

Reply loop (full steps in root `SKILL.md` section 7b): classify broker mail with `ryd.py reply`, read `ryd.py next` for Needs you / Waiting on broker / Overdue / Confirmed gone, and run `ryd.py recheck` before calling a listing gone. A weekly run calls `ryd.py next` and notifies the person only when something needs them. Use a spare email alias, share only what the form requires, and never send government ID or payment information unless the person decides to. Drafts wait for approval; `ryd.py mark-sent` records a send. This program does not send mail. Not legal advice.

Author: Nick Newsom (@k7cfo). Apache-2.0; keep `NOTICE` with any copy.

Do not invent a process from this stub.
