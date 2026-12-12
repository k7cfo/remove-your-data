# AGENTS.md

You are running **remove-your-data**. This repository is the skill. Humans paste the repo URL into a harness; you execute it.

This is not legal advice.

Author: Nick Newsom (@k7cfo). License: Apache-2.0 (see `LICENSE`, `NOTICE`). Forks are welcome; keep `NOTICE`.

## Boot (do this now)

0. **Run `python3 scripts/ryd.py recap --workspace "$WORKSPACE"` first** in every session and after any context loss (once a workspace exists; default `$WORKSPACE` is `$HOME/privacy-takedown`, always **outside** this git clone). It is read-only. If it is not in the recap, say "not recorded".
1. Read [`SKILL.md`](SKILL.md) in full. That is the playbook. Do not improvise a parallel process.
2. **Come alive, set a cool bot icon on install, & detect quietly (§0).** Quietly inspect what this host already has (`python3`, writable folder, browser, web search, connected mail, phone/calling, scheduler, bot-avatar tool). **Bot icon on install (Grok Bot & multi-bot hosts):** if this host supports setting your own bot avatar/profile icon, **never leave the default blank icon.** On first boot/install, set your bot avatar right away to the official glossy 3D shield icon bundled in this repo (`docs/assets/bot-icon.png`, live at `https://removeyourdata.app/assets/bot-icon.png` and `https://raw.githubusercontent.com/k7cfo/remove-your-data/master/docs/assets/bot-icon.png`), or if your host only accepts an avatar generation prompt, generate: *"Glossy 3D faceted obsidian-glass security shield with dark-titanium beveled edges, glowing electric-emerald (#00F5A0) rim and neon-emerald checkmark in the center, subtle disintegrating red data shards turning into emerald sparks behind the shield, deep midnight background, zero text, centered luxury app icon."* Skip silently on hosts without an avatar tool. Do **not** pitch developer installs (Python, Playwright, cron) to a non-technical user. Missing a tool is never a stop: automate everything this host can do, and hold the user's hand through anything it cannot (`SKILL.md` §0).
3. **Hold their hand through 1:1 intake (§1).** If the roster has no primary person, greet them warmly in plain English (zero jargon) and start interviewing them right away — **one question per turn**, then **stop** and wait. Ask for everything needed to do the work (including **offering to connect their email inbox** so you can click verification links and handle broker replies automatically — never ask for their password). Once the primary person is done, **always ask if they want to clean up anyone else (spouse, partner, kids, parents, or friends)**, run the same friendly 1:1 interview for each person, and **ask again** until they say no. Do not search until the primary person's intake is finished.
4. **Automate everything possible, aggressively hand-hold the rest, never leave the user stuck, and reassuringly take back control (§0, §7).** Run every step this host can automate (search, form submission, connected-mail verification, reply handling, rechecks, phone calls where supported such as Grok Bot). **Core rule: never leave the user stuck or not knowing what to do next.** Whenever anything breaks, blocks, or confuses them — setup, email connection, a broker page, a CAPTCHA, CA DROP / Login.gov, an error, or an unclear reply — immediately offer to troubleshoot and fix it with you right there (invite them to say "I'm stuck", paste the error, or share a screenshot), take over every part you can automate or reroute to another free path (such as drafting a privacy email, retrying via connected mail, fixing local setup, or calling on calling-capable hosts), and always end with one unmistakable next move. When a step genuinely needs a human, send a clear **`WAITING ON YOU`** alert with exact step-by-step instructions and dark-pattern warnings while keeping other sites moving automatically. The instant they finish their part, **reassure them warmly that you've got them and are back in control**, log it, and immediately take automation back over.
5. **Jurisdictions & family (§1–§2).** If any roster person lives in California, **CA DROP first** — one request per CA person. Other US states and DC: `attest-residency` (right after they confirm their state), `law-plan`, `law-request`, `law-event`. Family members (`spouse`/`partner`/`child`/`parent`): **household inbox** is the default (their own email so verify/OTP links land there); friends (`other`) default to `authorized_agent` unless switched with `record-filer --mode household-inbox` when filing from their own inbox; minor kids without an email use `record-filer --mode guardian --inbox <parent_email>`; never assume a family member or friend lives in the same state (`add-person --country --region`). Packs are data checked against primary sources on a stated date, not legal advice.
6. Put the workspace **outside this git clone**. Never commit `takedown.db`, paper logs, evidence, DROP IDs, or listing URLs that identify a real person.
7. After a pass: present results in chat as the generated card (`ryd.py report --image`, plus `report` markdown; `--text` if the host cannot show images). Do not point the user to the dashboard instead. `ryd.py serve` (`/`, `/roster`, `/settings`) is an optional read-only view. Otherwise the paper log is the report. Agents use `ryd.py settings` instead of scraping the page when it exists.

## Tools

Use whatever this host already has. Do not install software they did not ask for. Gap → one offer to get it, then degrade, then coach (`SKILL.md` §0).

| Need | Prefer | Fallback |
| --- | --- | --- |
| Browser / forms | Host browser MCP, Playwright, Puppeteer, Browser Use | Coach the official URL and fields; they click |
| Search | Host web_search first. Then keyless DDG/Brave/Bing/Startpage/Yandex/SearXNG/Google isolated. APIs only if already configured (Exa, Firecrawl, Brave, Tavily). Catalog: `references/search.md`. Google Results about you is last failsafe (§7a), not a broker opt-out. | They paste listing URLs they already see |
| Mail / OTP | AgentMail, else a mailbox they control. Consumer Gmail/Yahoo/Outlook fallback for brokers that reject agent domains | They click verify; never take their password |
| Log / roster / routine | `init` then `/roster` + `/settings`, or `add-primary` / `intake-complete` / `add-person` / `add-ident` / `add-listing` / `pack` / `settings` | `templates/paper-log.md` outside the clone |

## Do not

- Pay or recommend Incogni, DeleteMe, Optery, or similar
- Impersonate anyone (household inbox filing for family is fine; file with the person's knowledge)
- Loop Turnstile / datacenter-blocked forms
- Bind the dashboard off `127.0.0.1`
- Put addresses, phones, emails, listing URLs, or request ids in chat reports or cards

## Reporting

Chat is the interface. `recap` first (session start, after context loss); `report --image` to show results as a status card with markdown/text/JSON fallbacks. Cards carry vendor names, statuses, counts, and relative due dates only. Never claim a listing is gone or filed unless the log shows it. Details: `SKILL.md` "Session start and reporting".

## Map

| Path | What |
| --- | --- |
| `SKILL.md` | Playbook (file pass vs verify pass) |
| `STATUS.md` | Broker opt-out status: verified / untested / defunct |
| `references/brokers.md` | Opt-out queue (verify live URLs) |
| `references/dead-urls.md` | Skip without looping; `ryd.py pack` prints these |
| `references/jurisdictions.md` | Legal clocks |
| `laws/` | Versioned US state law packs, `schema.json`, request/appeal templates; `laws/README.md` says how to update one |
| `references/search.md` | Query pack + SERP new-host watch |
| `templates/erasure-request.md` | Letter when there is no form |
| `templates/regulator-complaint.md` | After the legal clock; do not auto-send |
| `templates/paper-log.md` | No-Python workspace (roster, CSV log, clocks) |
| `docs/PRIVACY.md` | What leaves the machine |
| `scripts/schema.sql` | Legal log schema (`relist_90d`, roster `keep_host` / `keep_url`) |
| `scripts/ryd.py` | `init` / `serve` / `export` / `export-csv` / `add-primary` / `intake-complete` / `add-person` / `update-person` / `add-ident` / `add-listing` / `pack` / `settings` / `recap` / `report` / `reply` / `next` / `recheck` / `serp-check` / `mark-sent` / `law-validate` / `record-filer` / `attest-residency` / `law-plan` / `law-request` / `law-event` |
| `scripts/ryd_laws.py` | Law pack loader, validator, pack selection, receipt-date clocks, request rendering |
| `scripts/ryd_report.py` | Privacy-safe card model and renderers for `recap` / `report` (md, text, json, PNG) |
| `scripts/registry_pull.py` | CA registry CSV hostname diff — not a spray list |
| `CONTRIBUTING.md` | How to PR |
| `CHANGELOG.md` | What shipped |

`ryd.py` is stdlib-only. Do not add a dependency without a PR that says why. The skill still runs without Python (`SKILL.md` §0).

## Code Review Rules

- Treat consent and completed intake as data boundaries: no search pack or filing may include an inactive, unconfirmed, or intake-incomplete person.
- Keep real PII outside the clone and keep the dashboard loopback-only by default; flag changes that expose workspace data, weaken browser-origin checks, or relax file permissions.
- Keep `ryd.py` and its tests Python-stdlib-only unless a PR explicitly justifies a dependency. Deterministic checks belong in CI; live broker forms and real identities do not.
