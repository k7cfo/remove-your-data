# Dead URLs

Hosts, paths, and mailboxes that 404, 410, null-MX, park, or permanently redirect off an opt-out. **Skip without looping.** File only via the replacement, if any.

`scripts/ryd.py pack` prints these as comments. Confirm a revival in a browser (not curl timeout alone) before removing a row. No PII.

| URL, host, or mailbox | How confirmed | Date (UTC) | Replacement |
| --- | --- | --- | --- |
| `optout@opendatausa.com` | DoH MX lookup: no MX. SOA `ns1.lander.d.parity.domains` (parking lander). | 2026-09-01 | `/contact` is also parked; cancel the letter. Leftover SERP is last-step after other live listings. |
| `opendatausa.com` (origin) | Parked (parity.domains lander). TLS EOF on `/`, `/contact`, `/privacy`. People and privacy URLs 404/park. | 2026-09-01 | None. Do not send a letter to a WHOIS privacy proxy after the origin parks. |
| `publicdatausa.com` / `www.publicdatausa.com` | DoH A lookup: no records. Distinct from Open Data USA. | 2026-09-01 | None until DNS returns. |
| `https://peekyou.com/about/contact/ccpa_optout/do_not_sell/` | HTTP 200 but only a "Domain Update" notice: `peekyou.com` is controlled by Atlas Data Privacy Corporation (Atlas v. PeekYou settlement). No form. | 2026-11-30 | None found. Do not file against this domain. |
| `peekyou.com` (origin) | `https://peekyou.com/` returns the same "Domain Update" notice, byte for byte, as the old opt-out path. No people pages left to search or file against. | 2026-11-30 | None. `ryd.py pack` no longer emits `site:peekyou.com`. |
| `https://clearbit.com/opt-out` | HTTP 404 | 2026-09-01 | https://www.hubspot.com/hubspot-privacy-preferences |
| `https://www.clearbit.com/opt-out` | HTTP 404 | 2026-09-01 | https://www.hubspot.com/hubspot-privacy-preferences |
| `https://www.hubspot.com/data-privacy/request` | HTTP 404 | 2026-09-01 | https://www.hubspot.com/hubspot-privacy-preferences |
| MyLife privacy Jotform paths that return **410** | Field notes: Jotforms disappear. A 410 can still SERP; dropped pages can reappear in Bing/Yahoo. | 2026-08 | Recheck the live URL. Do not send ID alone. Do not loop the 410 path. |
| Radaris regional mirrors that **404** after the name-index drops | Field notes. Name-index URL and a regional mirror can diverge. | 2026-08 | Recheck the remaining live URL. Do not loop 404 mirrors. A city teaser with no street or phone is not enough to refile. |
| `checkthem.com` (origin) | Parked (parking lander); no opt-out form or working mailbox. Field notes. | 2026-12-05 | None. Do not send a letter; no route. |
| `arrestfacts.com` (origin) | Rebranded to nkreeger.com; no records found. Field notes. | 2026-12-05 | None. Do not file against this domain. |
| `truepeoplesearch.net` | Down: HTTP 522 for 3+ days; origin unreachable. Field notes. | 2026-12-05 | None. Do not loop the dead host; recheck before use. |
| `priorityoptout@intelius.com` | Blocked/dead: delivery fails; mailbox does not accept opt-out mail. Field notes (EasyBackgroundChecks / Intelius). | 2026-12-05 | None. Use the Intelius opt-out form. |
| `removals@licensedata.org` | Dead: delivery fails; the registry address is no longer valid. Field notes. | 2026-12-05 | `contact@licensedata.org` |
| `privacy@arrests.org` | Dead: delivery fails; the registry address is no longer valid. Field notes. | 2026-12-05 | `info@arrests.org` |
| `legal@peopleconnect.us` (TruthFinder) | Address not found: the mailbox does not exist (delivery failure). Field notes. | 2026-12-06 | None. Use the TruthFinder opt-out form. |
| `legal@intelius.com` | Blocked by recipient policy: the message is refused before delivery. Field notes. | 2026-12-06 | None. Use the Intelius opt-out form or the PeopleConnect suppression tool. |
| `ancestrysupport@ancestry.com` | Non-working address: automated reply says the mailbox is not monitored. Field notes. | 2026-12-06 | https://support.ancestry.com (or the Ancestry Privacy Center) |

National Public Data is **not** on this list: `/optout.html` is Turnstile/403 from datacenter, but unique `/people/…` URLs still appear in field notes. See `STATUS.md` (`untested`).
