# ADR 0003: Source strategy and company discovery

- Status: Proposed
- Date: 2026-11-29
- Related: [0001 ingestion architecture](0001-ingestion-architecture.md), [0002 canonical job model](0002-canonical-job-model.md)

## Context

The prototype pulls from a mix of sources chosen for one person in Vienna: company ATS boards, one Austrian
job board read through its public search pages (karriere.at), free remote boards, RSS, and job-alert e-mails
read from the user's own inbox (including LinkedIn alerts). For a public commercial product the question is no
longer only "does it work" but also "are we allowed to use it commercially, at scale, and to show it to other
people".

What the prototype teaches about sources:

- **ATS board APIs are the best data**: straight from the employer, freshest, full snapshots per company
  (closure detection possible), and stable ids. Their weakness is coverage: you must know every company's
  board first. This makes company discovery a core capability, not an add-on.
- **Aggregators give breadth but weaker data**: partial views (no closure detection), redirect URLs, missing
  or truncated descriptions, and keys with quotas (the Adzuna free tier is described in the prototype's
  config as a 25-call trial, to verify).
- **Small remote boards are cheap but fragile and rate-limited** (Jobicy and Remotive ask for only a few
  calls a day according to the prototype's config comments; RemoteOK puts a legal notice into the first array
  element of its API response). Their terms (attribution, commercial use) were never checked.
- **Scraping national job boards (karriere.at) and reading alert e-mails are personal-use techniques.** They
  do not transfer to a public product without permission: the board's terms decide, and e-mail alerts are
  per-user data, not an ingestion source.

Facts in this ADR that are not confirmed from official documentation are marked **to verify**. None of the
terms, rate limits or licences below were confirmed from official documents in this session; all are marked
accordingly. A source may only be enabled in production after its row is verified (see Decision).

## Decision

### Tiers

1. **Tier 1, public ATS board APIs**: per-company endpoints the ATS vendor provides for career sites. Primary
   source. Full snapshots.
2. **Tier 2, official public employment-service APIs**: government job exchanges with documented APIs. Good
   breadth per country, usually free, often with registration.
3. **Tier 3, licensed aggregator APIs**: commercial or partner APIs with explicit terms. Breadth where tiers 1
   and 2 are thin; used under their licence only.
4. **Tier 4, feeds**: RSS/Atom, employer XML feeds, and schema.org `JobPosting` JSON-LD on employer career
   pages found through their sitemaps, respecting `robots.txt`.

Source priority for picking a job's representative posting follows the tier order (ADR 0002).

### Compliance gate

Every source has a row in the `source` table with `terms_status ∈ {verified, to_verify, blocked}`, the URL of
the terms it was checked against, and the check date. Production schedules only `verified` sources.
Development and fixture recording may use `to_verify` sources at very low volume. The HTTP User-Agent names
the product and a contact URL. `robots.txt` is honoured for every non-API URL.

### Inventory

Legend: **Access**: API (documented JSON/XML API), Feed (RSS/XML), Page (HTML page with structured data),
Undoc (endpoint used by the vendor's own career site, not documented as a public API). **In prototype**: ✓ if
`jobpilot/` already has a working connector.

#### Tier 1: ATS board APIs

| Source | In prototype | Countries | Access | Auth | Commercial-use terms | Rate limits | Freshness | Priority |
|---|---|---|---|---|---|---|---|---|
| Greenhouse Job Board API (`boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true`) | ✓ | Global, strong US/EU tech | API | None for GET | to verify | to verify | Real time (employer's live board) | P0 (M1) |
| Lever Postings API (`api.lever.co/v0/postings/{site}`, EU: `api.eu.lever.co`) | ✓ | Global, US/EU | API | None for GET | to verify | to verify | Real time | P0 (M1) |
| Ashby Posting API (`api.ashbyhq.com/posting-api/job-board/{name}`) | ✓ | Global, startups | API | None | to verify | to verify | Real time | P1 (M2) |
| SmartRecruiters Posting API (`api.smartrecruiters.com/v1/companies/{id}/postings`) | ✓ | Global, large enterprises | API, list + detail | None for public postings | to verify | to verify | Real time | P1 (M2) |
| Personio XML feed (`{slug}.jobs.personio.de/xml`, `.com`) | ✓ | DACH, EU SMEs | Feed (XML) | None | to verify | to verify | Real time | P1 (M2) |
| Recruitee Careers API (`{slug}.recruitee.com/api/offers/`) | ✓ | EU (NL, DE, PL) | API | None | to verify | to verify | Real time | P1 (M2) |
| Workable widget API (`apply.workable.com/api/v1/widget/accounts/{slug}`) | ✓ | Global SMEs | API (widget, documentation status to verify) | None | to verify | to verify | Real time | P1 (M2) |
| d.vinci (`{career-host}/jobPublication/list.json`) | ✓ | AT, DE | Undoc (to verify) | None | to verify | to verify | Real time | P2 (M2) |
| Workday CXS (`{tenant}.wdN.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs`) | ✓ | Global, large enterprises | Undoc | None | to verify; high risk | Shared host family answers 429 under parallel load (observed) | Real time | P3, only after terms check |
| onlyfy (`{slug}.onlyfy.jobs`) | ✓ | AT, DE | Page (HTML) | None | to verify | to verify | Real time | P3, only after terms check |
| Teamtailor | | EU (Nordics) | to verify (public job feed per career site) | to verify | to verify | to verify | to verify | P2 |
| BambooHR careers list | | US, global SMEs | to verify | to verify | to verify | to verify | to verify | P2 |
| Breezy HR | | US, global SMEs | to verify | to verify | to verify | to verify | to verify | P3 |
| JOIN | | DACH | to verify | to verify | to verify | to verify | to verify | P2 |
| softgarden | | DE, AT | to verify | to verify | to verify | to verify | to verify | P2 |
| SAP SuccessFactors, Oracle Taleo, iCIMS, Jobvite | | Global enterprises | Usually no public board API; career pages often carry JSON-LD (to verify per tenant) | to verify | to verify | to verify | to verify | Via tier 4 JSON-LD |

#### Tier 2: official public employment services

| Source | Countries | Access | Auth | Commercial-use terms | Rate limits | Freshness | Priority |
|---|---|---|---|---|---|---|---|
| Bundesagentur für Arbeit, Jobsuche API | DE | API (to verify: official documentation and status) | API key header, to verify | to verify | to verify | to verify | P1 (M7) |
| France Travail, "Offres d'emploi" API (francetravail.io) | FR | API | Registration, OAuth2 client credentials (to verify) | to verify | to verify | to verify | P1 (M7) |
| AMS (Arbeitsmarktservice), eJob-Room / alle jobs | AT | to verify whether a public API or data feed exists | to verify | to verify | to verify | to verify | P1 (M7) if available |
| job-room.ch (SECO) | CH | to verify | to verify | to verify | to verify | to verify | P2 |
| EURES | EU/EEA | to verify (partner access) | to verify | to verify | to verify | to verify | P2 |
| Arbetsförmedlingen / JobTech JobSearch and JobStream | SE | API | to verify | to verify (open data licence to verify) | to verify | to verify | P2 |
| NAV Arbeidsplassen public feed | NO | API | Token, to verify | to verify | to verify | to verify | P2 |
| USAJOBS API | US (federal jobs) | API | API key, to verify | to verify | to verify | to verify | P3 |
| UK, NL, BE, DK, FI, CA, AU public services | Several | to verify for each | to verify | to verify | to verify | to verify | P3, research item |

#### Tier 3: licensed aggregator APIs

| Source | In prototype | Countries | Access | Auth | Commercial-use terms | Rate limits | Freshness | Priority |
|---|---|---|---|---|---|---|---|---|
| Adzuna API | ✓ | ~20 countries (to verify list) | API | `app_id`, `app_key` | to verify (free tier and commercial plans) | Free tier limited, to verify | Daily (to verify) | P1 (M7) |
| Arbeitnow API | ✓ | DACH, EU | API | None | to verify | to verify | to verify | P2 |
| Jooble API | | Many | API | Partner key, to verify | to verify | to verify | to verify | P2 |
| Careerjet API | | Many | API | Affiliate id, to verify | to verify | to verify | to verify | P3 |
| Paid job data vendors (for example TheirStack, Coresignal, Techmap) | | Global | API / bulk | Paid | Licence per contract | Per contract | to verify | P3, only with funding |

#### Tier 4: feeds and structured pages

| Source | In prototype | Countries | Access | Auth | Commercial-use terms | Rate limits | Freshness | Priority |
|---|---|---|---|---|---|---|---|---|
| Employer career pages with schema.org `JobPosting` JSON-LD, found via sitemap | (partly: `importer.job_from_page`) | Global | Page | None | Employer's own site; `robots.txt` honoured; terms per site to verify | Self-imposed, 1 request per host every few seconds | Depends on site | P1 (M7) |
| Employer/ATS XML job feeds (Indeed-format XML that many ATS export) | | Global | Feed | None | to verify per feed | Self-imposed | Daily | P2 |
| We Work Remotely RSS | ✓ | Remote | Feed | None | to verify | to verify | to verify | P2 |
| Himalayas API | ✓ | Remote | API | None | to verify | to verify | to verify | P2 |
| Jobicy API | ✓ | Remote | API | None | to verify | Few calls a day (prototype config comment, to verify) | to verify | P3 |
| Remotive API | ✓ | Remote | API | None | to verify (attribution expected, to verify) | ~4 calls a day, 24 h delay (prototype config comment, to verify) | 24 h delayed | P3 |
| RemoteOK API | ✓ | Remote | API | None | to verify (legal notice inside API response) | to verify | to verify | P3 |
| Generic RSS/Atom (user-added feeds) | ✓ | Any | Feed | None | Per feed | Self-imposed | Per feed | P3 |

#### Excluded

| Source | Reason |
|---|---|
| LinkedIn (site, API, alert e-mails, any scraping) | Explicitly excluded by project rule. |
| Indeed, StepStone, Glassdoor, XING, Monster and similar boards, by scraping | Terms of these sites forbid or restrict automated access (to verify per site; excluded until a licensed API or partner feed exists). |
| karriere.at search pages (used by the prototype) | Personal-use scraping. Excluded from the platform until its terms are checked and permission or a partner feed is obtained. |
| willhaben, jobs.at, devjobs.at pages | Same as above; to verify. |
| Job-alert e-mails | Per-user inbox data, not an ingestion source. May return later as an opt-in per-user import feature, with LinkedIn links dropped. |
| Any site behind login, CAPTCHA or bot protection | Project rule: never solve or bypass bot checks. |
| Scraping marketplaces (ready-made scrapers of the sites above) | Inherit the excluded sites' terms problems. |

### Company discovery

The registry (`company`, `company_alias`, `company_domain`, `crawl_target`) is seeded once and then grows
continuously.

**Seeding**

1. Import the prototype's `[[companies]]` from `config.example.toml` (about 60 verified boards, mostly Vienna)
   as the first `crawl_target` rows. This gives M1/M2 real targets without any discovery code.
2. Curated lists of board tokens per ATS (from public lists, partner data or manual research; licence of any
   third-party list to verify before import).
3. Open company data with websites, for example Wikidata (CC0, to verify) or national registers with APIs
   (UK Companies House, others to verify), giving `company_domain` rows to run detection on.
4. Later: companies that users add or ask for (multi-tenant milestone).

**Growing (snowballing)**

Every ingested posting's `url` and `apply_url` (from every tier) are matched against the ATS URL pattern
table. A match yields a candidate board, for example:

| ATS | Pattern (illustrative) | Token |
|---|---|---|
| Greenhouse | `boards.greenhouse.io/{token}`, `job-boards.greenhouse.io/{token}`, `boards.eu.greenhouse.io/{token}` (to verify), embed `?for={token}` | `{token}` |
| Lever | `jobs.lever.co/{site}`, `jobs.eu.lever.co/{site}` | `{site}` + region |
| Ashby | `jobs.ashbyhq.com/{name}` | `{name}` |
| SmartRecruiters | `jobs.smartrecruiters.com/{company}`, `careers.smartrecruiters.com/{company}` | `{company}` |
| Personio | `{slug}.jobs.personio.de`, `.com` | `{slug}` + TLD |
| Recruitee | `{slug}.recruitee.com` | `{slug}` |
| Workable | `apply.workable.com/{slug}` | `{slug}` |
| Workday | `{tenant}.wd{N}.myworkdayjobs.com/{locale?}/{site}` | `tenant.wdN/site` |

Aggregators and employment services that link to employer ATS pages therefore discover new boards as a side
effect, which is the cheapest growth path.

**Detecting the ATS of a company with a known website**

1. Fetch the home page and the usual career paths (`/careers`, `/jobs`, `/karriere`, `/stellenangebote`,
   `/en/careers`, plus links whose text matches a multilingual "careers/jobs" word list), respecting
   `robots.txt`, at most a few requests per company.
2. Match the final URLs, links, `iframe`/`script` sources and embed widgets against the pattern table above
   (fingerprints, for example a Greenhouse embed script or a Personio link).
3. If the page carries schema.org `JobPosting` JSON-LD without a known ATS, register a tier 4 JSON-LD target.
4. Last resort: probe slug candidates against each ATS API, as `jobpilot.sources.discover` does today, with a
   hard request budget per company and generalised slug rules (legal-suffix lists for many countries, Unicode
   transliteration).

**Verification and lifecycle**

A candidate board becomes `active` only if the API answers successfully and the employer name in the
response (or on its career page) matches the company with a normalized-name similarity above a threshold;
this prevents attaching a different company that happens to own the same slug. Board statuses:
`candidate → active → dormant` (no open jobs for 30 days, fetched weekly) `→ gone` (404 on two consecutive
fetches, kept for history). Fetch intervals adapt to how often a board changes (ADR 0004).

## Alternatives considered

- **Aggregators first** (Adzuna/Jooble everywhere). Fast breadth, but partial snapshots, redirect URLs, quotas
  and licence costs; and the data is second-hand. Rejected as the primary strategy, kept as tier 3.
- **Scrape the big national job boards.** Highest coverage, but terms conflicts, bot protection, legal risk
  for a commercial product and constant breakage. Rejected.
- **Buy a commercial job data feed.** Best coverage per effort, but not affordable on a student budget.
  Kept as a later option.
- **Discovery only by slug probing.** Works for a single user (the prototype), but costs many requests per
  company and matches wrong companies. Kept only as a last resort.

## Consequences

- Coverage grows with the registry; discovery quality directly drives product quality.
- The compliance gate makes legal review a recurring task: every new source needs a verified terms row before
  production use.
- The platform starts with less breadth in Austria than the prototype (karriere.at excluded) until tier 2
  (AMS, if available) or a partnership closes the gap.
- Undocumented endpoints (Workday, d.vinci, onlyfy) are lower priority and may never be enabled.

## Open questions

- Terms, rate limits and commercial-use conditions of every source marked "to verify", starting with
  Greenhouse and Lever (needed for M1 live runs) and the tier 2 services of DE, FR and AT.
- Does AMS offer a public API or data feed usable by a commercial product?
- Are Workday career-site endpoints acceptable to use at all? If not, Workday employers are reached only via
  JSON-LD on their career pages (to verify whether those pages carry it).
- Attribution: which sources require visible attribution or linking back, and how the UI shows it.
- Which countries come first after DACH? This determines which tier 2 services to integrate.
