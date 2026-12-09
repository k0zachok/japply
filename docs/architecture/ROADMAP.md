# JobMan platform roadmap

- Date: 2026-11-29
- Branch: `feat/platform-backbone`
- Architecture: [0001](0001-ingestion-architecture.md), [0002](0002-canonical-job-model.md),
  [0003](0003-source-strategy.md), [0004](0004-storage-and-runtime.md)

Work one milestone at a time. A milestone is done only when every item of its definition of done is checked
and every verification command passes on a clean checkout.

## Rules for every milestone

- New code lives in `src/jobman/` (src layout), tests in `tests_jobman/`. Nothing under `jobpilot/` or
  `tests/` changes; the prototype's suite keeps passing.
- Python 3.12, uv, Pydantic v2, httpx, SQLAlchemy 2 + Alembic, pytest, ruff, mypy strict for `src/jobman`.
  Full type hints, no TODOs, no dead code, specific exceptions, failures logged with context.
- Connector tests use recorded fixtures (`respx` mocks for httpx); **no live network in CI**. A pytest guard
  fails any test that opens a real socket to a non-local host.
- Database tests run against a real Postgres (Docker locally, a service container in CI).
- Recorded fixtures are scrubbed of e-mail addresses and phone numbers and reviewed before commit.
- Conventional commits; review `git diff --stat` before every commit.

Standard checks, referred to below as **the standard checks**:

```bash
uv sync --locked
uv run ruff format --check src tests_jobman
uv run ruff check src tests_jobman
uv run mypy src/jobman
uv run pytest
python -m unittest discover tests          # the prototype's suite, unchanged
```

---

## M1: Skeleton, canonical model, two ATS connectors into Postgres

**Scope**

- `pyproject.toml` (uv, Python 3.12, `jobman` package in `src/`, console script `jobman`), `uv.lock`,
  ruff and mypy (strict for `src/jobman`) configuration, pytest configuration with `testpaths =
  ["tests_jobman"]`.
- `compose.yaml` with a Postgres service for local development; `.env.example` with `DATABASE_URL`.
- GitHub Actions workflow running the standard checks with a Postgres service container.
- Canonical model from ADR 0002: enums, `Location`, `Salary`, `RemoteEligibility`, `Organization`,
  `JobPosting`, `PostingRecord`; posting key, UUIDv5 posting id, canonical URL, content hash.
- Shared helpers: HTML to text, date parsing (ported behaviour of `jobpilot.core.strip_html` and `to_iso`,
  with tests covering the same cases).
- Minimal HTTP client wrapper (timeouts, User-Agent, simple retry on 429/5xx with backoff); full rate
  limiting and circuit breaker come in M2/M6.
- Connectors: **Greenhouse** and **Lever** (US and EU hosts), with `list_postings` and pure `normalize`.
- Storage: SQLAlchemy models and the first Alembic migration for `source`, `company`, `crawl_target`,
  `fetch_run`, `raw_posting`, `posting`. Repository functions for idempotent upserts; `first_seen_at` /
  `last_seen_at` maintained.
- CLI: `jobman ingest --source greenhouse --board <token>` runs one crawl end to end (fetch, raw store,
  normalize, upsert, `fetch_run` row) and prints counters.
- Recorded fixtures for at least two real boards per connector (including one Lever EU board).

**Out of scope**: other connectors, closed detection, enrichment (geocoding, language, salary parsing beyond
what the source structures), dedup across sources, scheduler/worker, discovery, deployment.

**Definition of done**

- [ ] The standard checks pass locally and in CI.
- [ ] `normalize` of every fixture yields a valid `JobPosting`; tests assert concrete field values (title,
      company, locations, date_posted vs source_updated_at, url) for at least 3 postings per connector.
- [ ] Ingesting the same fixture twice creates no new rows and changes only `last_seen_at` (idempotency test).
- [ ] A changed fixture payload creates a new `raw_posting` row and updates the posting's `content_hash`.
- [ ] Naive datetimes are rejected by the model; all stored timestamps are UTC (test).
- [ ] Lever falls back from the US to the EU host on 404 (test with fixtures).
- [ ] Manual live smoke run (not in CI) works:

```bash
docker compose up -d db
uv run alembic upgrade head
uv run jobman ingest --source greenhouse --board bitmovin
uv run jobman ingest --source lever --board unzer
docker compose exec db psql -U jobman -c "select source_id, count(*) from posting group by 1;"
uv run alembic downgrade base && uv run alembic upgrade head   # migrations reversible
```

---

## M2: More ATS connectors and a robust HTTP layer

**Scope**

- Connectors: Ashby, SmartRecruiters (list + detail, country filter), Personio (XML, `.de`/`.com`),
  Recruitee, Workable; d.vinci only if its terms row is verified (ADR 0003).
- Detail fetching only for new or changed postings, with a per-target budget.
- Persist the resolved Lever region in `crawl_target.params` so EU boards do not cost a US 404 on every crawl;
  the expected US 404 during Lever region fallback must not count as an http_error; fixed for free once the
  region is persisted.
- HTTP layer: per-host-group token bucket, retries with exponential backoff and jitter, `Retry-After`.
- `ListingResult.complete` set correctly by every connector; closed detection for FULL snapshot targets
  (`OPEN → MISSING → CLOSED`, reappearance reopens) per ADR 0002.
- Fixture recorder: `jobman fixtures record --source S --board B` with e-mail/phone scrubbing.
- `source` rows with `terms_status`; `ingest` refuses non-`verified` sources unless `--dev` is given.

**Out of scope**: Workday, onlyfy, discovery, geocoding, cross-source dedup, scheduler.

**Definition of done**

- [ ] The standard checks pass.
- [ ] Each new connector has fixtures for at least two boards and field-level normalize tests.
- [x] Closed detection tests: missing once → `MISSING`; missing twice after ≥12 h → `CLOSED`; incomplete
      crawl changes nothing; reappearance → `OPEN`; empty listing on a large board is treated as incomplete.
- [ ] Rate limiter and retry tests with a fake clock (no real sleeping in tests).
- [ ] Terms for Greenhouse, Lever and each M2 connector checked and recorded in `source` (verified or
      blocked), with the official URL.

```bash
uv run pytest tests_jobman -k "connector or closed or ratelimit"
uv run jobman fixtures record --source ashby --board n8n --dev   # manual, then review the diff
```

---

## M3: Company registry and ATS discovery

**Scope**

- `company`, `company_alias`, `company_domain` tables; company resolution by crawl target, domain, normalized
  name (multi-country legal suffix list).
- Seed import of the prototype's `[[companies]]` list from `config.example.toml` (read only).
- ATS URL pattern table and snowball detection from ingested `url`/`apply_url`.
- Career-page fingerprinting for a company domain (robots.txt honoured, request budget).
- Slug probing as last resort with a budget; board verification by employer name similarity.
- Board lifecycle `candidate → active → dormant → gone`.
- CLI: `jobman discover --company "Name" [--domain example.com]`, `jobman companies import-seed`.

**Out of scope**: third-party company lists whose licence is unverified, tier 2–4 sources, scheduler.

**Definition of done**

- [ ] The standard checks pass.
- [ ] Pattern tests: at least 3 URL examples per ATS map to the correct `(source, key, host)`.
- [ ] Fingerprint tests on saved career pages (fixtures) for at least 5 ATS.
- [ ] Verification rejects a board whose employer name does not match (test with a colliding slug).
- [ ] Seed import is idempotent (run twice, same rows).

```bash
uv run jobman companies import-seed --file config.example.toml
uv run jobman discover --company "Bitmovin" --dev    # manual live check
```

---

## M4: Normalization and enrichment

**Scope**

- GeoNames import (extract chosen in this milestone), location parser, `geocode_cache`, country inference
  from board and posting context.
- `GeoRegion → countries` mapping table; remote policy and eligibility classification.
- Description language detection (library chosen and licence verified here).
- Employment type / program type / seniority classification, porting and generalising
  `jobpilot/match.py` `TYPE_PATTERNS`, `REMOTE_WORDS`, `GERMAN_FLUENT` to multiple languages.
- Salary parser for text (currency, period, gross/net, 14 payments, minimum + overpayment).
- `jobman renormalize --source S` over the raw store; normalizer versions.
- Lever commitment values beyond the exact-match table (seen: Permanent, Short Term) need classifier rules;
  Greenhouse multi-city location.name strings (e.g. 'Vienna; Klagenfurt; Berlin') need splitting.

**Out of scope**: online geocoders, LLM enrichment, cross-source dedup.

**Definition of done**

- [ ] The standard checks pass.
- [ ] Table-driven tests: ≥50 real location strings from fixtures (several countries and languages) with
      expected country/city; ≥30 salary strings with expected structured values; type classification cases
      ported from the prototype's behaviour.
- [ ] Renormalize is idempotent and needs no network (socket guard active).
- [ ] Health output shows unresolved-location and parse-error rates per source.

```bash
uv run jobman renormalize --source greenhouse
uv run jobman health
```

---

## M5: Cross-source dedup

**Scope**

- Normalized title, location key, canonical URL keys; exact dedup on write.
- Near-duplicate pass (company + country blocking, shingle Jaccard, title similarity), SimHash column.
- `job` and `job_posting` tables, representative posting selection, merge/split operations, audit trail.
- A labelled sample (from fixtures and live data) to tune thresholds.

**Out of scope**: embedding-based similarity, user-facing review UI.

**Definition of done**

- [ ] The standard checks pass.
- [ ] Tests: same role in two cities stays two jobs; aggregator copy of an ATS posting joins the ATS job;
      company spelling variants resolve to one company and dedup; split restores the previous state.
- [ ] Precision ≥ 0.95 and recall reported on the labelled sample (script output committed in the PR
      description).

```bash
uv run jobman dedup --since 7d
uv run python -m jobman.dedup.evaluate --sample tests_jobman/fixtures/dedup_sample.json
```

---

## M6: Scheduling, worker and resilience

**Scope**

- Lease-based claiming of `crawl_target` and `task` with `SKIP LOCKED`; adaptive intervals; failure backoff.
- Circuit breaker per host group; per-target `failing` state.
- Periodic tasks (dedup pass, retention, TTL closure of PARTIAL sources) with per-period `dedup_key`.
- `jobman worker --threads N`; graceful shutdown (finish or release leases on SIGTERM).
- Structured JSON logging finalised; `source_health` view; `jobman health` with exit codes.
- Follow-ups from the M2a review:
  - `ensure_source` updates the `source` row only when the terms columns differ (`where=` clause), to avoid
    row-lock contention between parallel workers.
  - Revisit token refill during a `Retry-After` block (a burst fires right after the block ends) if a vendor
    complains or bursts are raised above 2.
  - A 404 logs both `http_request` and `http_not_found`; keep one when observability is reworked.

**Out of scope**: multiple hosts, distributed rate limiting, external monitoring services.

**Definition of done**

- [ ] The standard checks pass.
- [ ] Concurrency tests on real Postgres: two workers never claim the same target; an expired lease is
      reclaimed; SIGTERM releases leases.
- [ ] Breaker tests: opens after configured failures, postpones targets, half-open trial closes it.
- [ ] A local 2-hour soak run over all seed boards completes with no stuck leases and plausible health output.

```bash
uv run jobman worker --threads 4 --dev     # manual soak, then:
uv run jobman health
```

---

## M7: Tier 2–4 sources

**Scope**

- Official employment-service connectors for the first target countries (candidates: Bundesagentur für
  Arbeit, France Travail, AMS if an API exists), each only after its terms row is verified.
- Adzuna (licence verified), as a PARTIAL `query` target type with query partitions.
- JSON-LD career-page connector (sitemap discovery, robots.txt, per-host politeness).
- TTL-based closure for PARTIAL sources.

**Out of scope**: any excluded source (ADR 0003), paid data vendors.

**Definition of done**

- [ ] The standard checks pass.
- [ ] Each connector: fixtures, normalize tests, verified `source` row with terms URL and date.
- [ ] JSON-LD connector tests: nested `@graph`, list `@type`, multiple postings per page, robots.txt
      disallow respected.
- [ ] Snowball discovery measured: number of new boards found from tier 2–4 apply URLs over one week.

---

## M8: Deployment

**Scope**

- Deployment decision recorded (ADR 0004 Option A or B, **decision needed** before starting).
- Production container image, Compose file or infrastructure definition, secrets via environment, migrations
  on deploy, TLS if an endpoint is exposed.
- Backups (nightly), documented and tested restore; retention task live; uptime/health alerting.
- Runbook: deploy, rollback, restore, rotate secrets, disable a source.

**Out of scope**: public API, user accounts, high availability.

**Definition of done**

- [ ] The standard checks pass; image builds in CI.
- [ ] Restore of last night's backup into a fresh database succeeds and `jobman health` reports on it.
- [ ] A week of unattended operation with health within thresholds; monthly cost observed and recorded.

```bash
docker build -t jobman .
docker compose -f compose.prod.yaml up -d
docker compose -f compose.prod.yaml exec worker jobman health
```

---

## Later milestones (scoped when reached)

- **M9: Matching.** pgvector, embeddings of postings, candidate profiles, port of the prototype's LLM scoring
  with validated structured output; job descriptions treated as untrusted prompt input.
- **M10: Accounts and tenancy.** Authentication, tenant isolation (row-level security or tenant keys),
  per-user data retention ADR, consent, data export and deletion.
- **M11: Tailoring.** Cover letter and CV rewriting from the prototype's `tailor.py`, facts only from the
  user's CV.
- **M12: Apply.** Port of the Playwright form engine with the `tests/forms` fixture approach; legal and terms
  review per ATS; dry run by default; never CAPTCHAs, never LinkedIn; personal facts only from the user's
  stored answers.

## Decisions needed (tracked here until resolved)

| Decision | Needed before | ADR |
|---|---|---|
| Deployment target: Hetzner + Compose vs Azure Container Apps + Flexible Server; availability of student credits | M8 | 0004 |
| Terms of every other source before enabling it | Per connector | 0003 |
| First countries after DACH (drives tier 2 integrations) | M7 | 0003 |
| Use of undocumented endpoints (Workday, d.vinci, onlyfy) at all | M2 / M7 | 0003 |
| Retention periods and legal basis for third-party personal data in postings | M8 | 0004 |
| Scale and freshness targets for the first public release | M6 | 0001 |
| Legal review of source terms and posting display policy | M8 | 0003 |

## Decisions

Recorded 2026-11-29 by the maintainers while starting M1.

- **M1 is development only.** Connectors are tested against recorded fixtures; nothing runs on a schedule.
- **Live traffic during development:** only in explicitly confirmed sessions, with the maintainers' confirmation
  each time. A recording session names its boards up front, sends one request per board plus at most one retry
  with the JobMan User-Agent, trims each recording to at most 20 postings, scrubs recruiter names, e-mail
  addresses and phone numbers, and shows the scrubbed files before they are saved as fixtures. M1 has one
  recording session (2 Greenhouse boards, 2 Lever boards, one of them on `api.eu.lever.co`) and at most one
  confirmed manual smoke run (one Greenhouse board, one Lever board).
- **Deployment target:** deferred to M8.
- **Logging:** structlog, JSON lines on stdout (closes the ADR 0004 open question).
- **Scale assumptions:** as in ADR 0001 and 0004.
- **Schema growth:** each milestone's migration adds only the columns that milestone reads or writes; M1 stores
  the full `PostingRecord` of ADR 0002.
- **Company in M1:** `jobman ingest --company "Name"` (optional) is stored in `crawl_target.params`; the
  employer name is the source's own field, else that name, else the board token. `company_id` stays NULL and
  the `company` table stays empty until M3.
- **Local Postgres:** `docker-compose.yml` (instead of `compose.yaml`), service `db`, credentials from `.env`.
- **Unparseable source dates** become `None` and are logged as `date_unparseable` warnings; counting them in
  health output belongs to M4/M6.

Recorded 2026-11-29 by the maintainers for M2 slice M2a (HTTP and source-terms foundation).

- **Rate limit:** a token bucket per host group, keyed by the connector's `host_group`; every request passes
  it. Defaults are 1 request/second and burst 2 (`Settings.jobman_rate_limit_per_s`,
  `jobman_rate_limit_burst`), the same for every group. Per-source or per-target overrides (ADR 0004 puts them
  on the `source` row) are deferred until a source's official limits are verified or Workday is added.
  Single-threaded until M6.
- **Retry-After:** on 429 or 503 with a `Retry-After` header (delta-seconds or HTTP-date) the client waits
  that long instead of the backoff delay and blocks the whole host group in the limiter for that period; the
  wait consumes one attempt. A `Retry-After` above 120 s raises `HttpStatusError` without waiting; a malformed
  header falls back to the backoff delay. `RetryPolicy` and the retryable statuses are unchanged.
- **Retry-After sleeps in-process for now:** sleeping up to 120 s stands in for ADR 0004's "postpone the whole
  target" until M6 provides a task queue.
- **404 is a lifecycle signal, not an error:** every 404 raises `HttpNotFoundError` (a `HttpStatusError`), is
  logged as `http_not_found` at info level and is never counted in `http_errors` (it still counts as a
  request). Greenhouse maps it to `BoardNotFoundError`; Lever uses it to try the other region.
- **Lever region:** `ListingResult.params_update` (empty by default) is merged into `crawl_target.params` by
  the runtime after a successful listing. Lever tries `params["lever_region"]` (`us` or `eu`) first, otherwise
  US then EU, each host at most once, and returns the region that answered. A stale stored region costs one
  404 and is corrected; both hosts 404 raises `BoardNotFoundError`.
- **Source terms:** declared in code as `Connector.terms` (`SourceTerms`: status `verified | to_verify |
  blocked`, url, checked date) and synced to the `source` row on every crawl; all other `source` columns stay
  insert-once. The column is `terms_checked_on` (a date), replacing ADR 0004's `terms_checked_at`. Greenhouse
  and Lever ship as `to_verify`. `jobman ingest` always refuses `blocked`, even with `--dev`; it refuses
  `to_verify` unless `--dev` is given, and then logs a `terms_unverified` warning.

Recorded 2026-11-29: terms check for Greenhouse and Lever.

- **Greenhouse verified:** the official Job Board docs state that job board data is publicly available and that
  GET endpoints need no authentication; no terms bind non-customers (the MSA binds customers only).
  URL: https://docs.greenhouse.io/job-board.html.
- **Lever verified:** the official Postings API docs state that published postings are publicly viewable and may
  be scraped by third parties; the only documented rate limit is on application POSTs.
  URL: https://github.com/lever/postings-api.
- **Scope of "verified":** the vendor's terms permit third-party reading. It does not cover rights in
  employer-written posting text (public display policy decided before M8) or personal data in postings (the
  existing M8 retention and legal basis decision). Applications are never submitted through these APIs;
  candidates go to the hosted apply URL.
- **Legal review:** a legal review of the source and display policy happens before the first public release
  (M8). These entries supersede the "to verify" commercial-use cells for Greenhouse and Lever in ADR 0003; the
  ADR itself is not edited.

Recorded 2026-11-30 by the maintainers for M2 slice M2b (closed detection).

- **Scope:** closed detection runs only for `FULL` snapshot sources. `PARTIAL` sources (`EXPIRED`, `TTL`),
  `DETAIL_GONE` and job-level `closed_at` come later.
- **Presence comes from raw listing ids:** a posting counts as listed when its
  `posting_key(source, namespace, external_id)` is in the listing, even if its `normalize()` fails. A parse
  error never makes a posting `MISSING`.
- **Transitions** run in the transaction that stores the items and the run's counters, as set-based
  `UPDATE`s scoped by `posting.crawl_target_id`, in this order: reopen, close, mark missing. A posting absent
  from a complete listing becomes `MISSING` (`missing_since` = the crawl's `seen_at`; an already `MISSING`
  posting keeps its original `missing_since`). A `MISSING` posting absent again from a complete listing with
  `missing_since` at least 12 h before `seen_at` becomes `CLOSED` with `ABSENT_FROM_SNAPSHOT`.
- **Reappearance on incomplete listings:** a `MISSING` or `CLOSED` posting that is listed again goes back to
  `OPEN` on any successful listing, complete or not, and `missing_since`, `closed_at` and `close_reason` are
  cleared. Incomplete listings never mark postings `MISSING` or `CLOSED`.
- **Empty-listing threshold:** a listing reported complete but with no items, while the target has at least
  5 `OPEN` postings, is treated as incomplete. No missing or close transitions run, `fetch_run.complete` is
  stored as false, `crawl_target.last_complete_at` is not set, and a `listing_suspiciously_empty` warning is
  logged with `crawl_target_id` and `open_count`.
- **BOARD_GONE from the previous finished `fetch_run`:** when a board answers not found, the target's
  immediately previous finished run (`finished_at` set, ordered by `started_at`) is read. Only if that run is
  also `not_found` and started at least 12 h before the current run are all `OPEN` and `MISSING` postings of
  the target closed with `BOARD_GONE`. An `ok` or `failed` run in between resets the sequence, and a single
  `not_found` closes nothing.
- **`fetch_run` counters:** `missing`, `closed` (`ABSENT_FROM_SNAPSHOT` and `BOARD_GONE` closures in that run)
  and `reopened` are stored per run (migration `0003`) and shown in the crawl summary line. `CLOSED` postings
  are never re-closed or re-counted. A run whose item transaction fails stores 0 for all three.
- **ADR 0004 refinement:** these entries refine ADR 0004's "Closed detection runs only at the end of a crawl
  marked `complete`" (reopening also runs on incomplete listings, and `BOARD_GONE` runs at the end of a
  `not_found` run), and `reopened` extends its `fetch_run` column list. The ADR itself is not edited.

Recorded 2026-11-30 by the maintainers for M2 slice M2c (fixture recorder).

- **Command:** `jobman fixtures record --source S --board B [--dev] [--force] [--fixtures-dir PATH]` writes
  `<fixtures-dir>/<source>/<board>.json` (default directory `tests_jobman/fixtures`, relative to the working
  directory, which must exist). The board must match `[A-Za-z0-9][A-Za-z0-9._-]{0,199}` (the 200-character
  `CrawlTarget.key` limit) because it becomes a file name. The file holds the response body unchanged in
  structure: 2-space indentation, UTF-8 with `ensure_ascii=False`, trailing newline. Nothing is trimmed;
  trimming and recruiter names stay a manual review step before commit, and the summary says so.
- **Capture:** `RecordingHttpClient` subclasses `HttpClient` and overrides only `get_json`. It records
  (url, params, decoded body) of each successful call. The recorder runs the registry connector's own
  `list_postings`, so the recording is exactly what the connector received. Connectors and `HttpClient` are
  unchanged.
- **Retry budget:** the recorder's client uses `RetryPolicy(max_attempts=2)`, i.e. at most one retry per
  request. A `Retry-After` wait also consumes that retry. The Lever US 404 then EU request is region fallback,
  not a retry. The normal rate limiter, User-Agent and timeout apply.
- **Settings split:** `HttpSettings` holds the contact URL, timeout, rate limit and burst; `Settings(HttpSettings)`
  adds `database_url`. The recorder reads `HttpSettings` only and needs no database; `ingest` is unchanged.
- **Terms gate:** shared with `ingest` (`blocked` always refused, `to_verify` only with `--dev`, plus a
  `terms_unverified` warning). It is checked before settings, the filesystem or the network. ADR 0003 allows
  recording from `to_verify` sources at very low volume.
- **Scrub patterns** (`jobman.fixtures.scrub`), applied to every string value (dict values and list items;
  keys and non-string values untouched), e-mail first:
  - E-mail `[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}` is replaced with `redacted@example.invalid`.
  - Phone
    `(?<![\w/=&?#.+-])(?=\+?(?:[ ()./-]{0,2}\d){8})(?:\+[1-9]\d{7,14}|(?:\+|00)[1-9]\d{0,2}(?:[ .-]?\(\d{1,4}\)\d{0,8})?(?:[ ./-]\d{1,8}){1,5}|\(?0[1-9]\d{0,4}\)?[ /-]\d{3,8}(?:[ -]\d{2,8}){0,3})(?![\w/-])`
    is replaced with `+00 000 000000`. It covers `+`/`00` international numbers (with an optional `(0)` group)
    and grouped national numbers with a leading 0 (with optional area-code parentheses).
  - Tested negatives:
    - ISO dates and timestamps, including `+00:00` / `+01:00` offsets;
    - numeric ids, UUIDs, and ids in URL paths and query strings;
    - salary amounts (`60 000`, `€50,000 - €70,000`, `€ 55.000 - 65.000`, `EUR 4.000,00`,
      `CHF 100 000 - 120 000`, `+30 000 EUR bonus`);
    - year ranges (`2020-2024`, `(2020) 2024`);
    - `dd/mm/yyyy` and `dd.mm.yyyy` dates;
    - version numbers, `ISO 27001`, `+20%` and `+ 3 years`.

    All 4 committed fixtures scrub to themselves.
- **Placeholders:** placeholders already present are neither changed nor counted. The CLI prints the
  replacement count per category.
- **Overwrite rule and exit codes:** an existing target file without `--force` is refused before any request.
  With `--force` it is replaced atomically (temp file in the same directory, then `os.replace`), so a failed
  run never leaves a partial or modified file. The exit codes are:
  - 6 (`EXIT_OUTPUT`): missing fixtures directory, or the file exists without `--force`;
  - 3: board not found;
  - 4: other connector or HTTP errors, the single-response limit, or a write error;
  - 5: terms refusal.

  Every failure prints one line on stderr and writes nothing.
- **Single-response limit:** one `list_postings` call must produce exactly one successful response, otherwise
  the run fails and lists the captured URLs. Later extensions:
  - Multi-request sources (SmartRecruiters list + detail) would record the ordered list of captures in one
    file per board, replayed by URL, under a per-source request budget.
  - Non-JSON sources (Personio XML) need a text capture path on `HttpClient`, written as `<board>.xml` with
    scrubbing applied to text nodes.
- **No live recording in M2c:** the recorder is tested with respx only; the first live recording happens in a
  confirmed recording session as decided for M1.

Recorded 2026-12-05 by the maintainers for M2 slice M2d (Ashby).

- **Terms check, Ashby to_verify:** the official Job Postings API docs give a keyless GET example for populating
  a careers page, but do not state that the data is public, who may read it, or any rate limit. Ashby's Customer
  Terms of Service bind customers only and contain no clause on public job boards, the posting API or automated
  access. Nothing forbids third-party reading and nothing permits it, so the source stays `to_verify`: recording
  and development with `--dev` only, no scheduled runs. Path to verified: written confirmation from Ashby, or an
  explicit statement in their docs, that third parties may read the endpoint.
  URL: https://developers.ashbyhq.com/docs/public-job-posting-api.
- **Unlisted postings:** items with `isListed` explicitly `false` are skipped as not part of the listing, without
  making it incomplete; one `listing_unlisted_skipped` line logs their count. Closed detection treats absence as
  closure, which is the right outcome for postings the employer unlisted. A missing or non-boolean `isListed`
  counts as listed.
- **Item id unconfirmed:** the docs' per-job field table has no `id` (other Ashby docs say postings are
  identified by an id). The connector takes ids from `item_id` like Greenhouse and Lever, with no fallback; an
  item without an id makes the listing incomplete and logs `listing_item_without_id`. The first recording
  confirms whether `id` exists.
- **Unknown board behaviour unconfirmed:** the docs do not state what an unknown board returns. The connector
  maps 404 to `BoardNotFoundError` like the other connectors. If Ashby instead answers 200 with an empty `jobs`
  list, `BOARD_GONE` never triggers for Ashby targets and the empty-listing safeguard is the only guard. The
  probe request in the first recording session settles this.
- **publishedAt:** `publishedAt` is mapped to `date_posted` per ADR 0002. The docs describe it as "when the job
  was last published", which may differ from the first publication date if an employer re-publishes. This is an
  open point: it can only be settled by comparing repeated crawls of the same postings (does `publishedAt` change
  for an unchanged posting?), not by a single recording. Re-check once two crawls of a board exist; if
  `publishedAt` does move, remap it to `source_updated_at` in a follow-up and record that as a Decision. Do not
  decide it from the first recording.
- **Salary mapping deferred:** `compensation` is not mapped to `base_salary` in this slice, because its shapes
  need real fixtures (the docs' field table puts `compensation` under `jobs[]`, their example at the top level,
  and the tier and component fields are documented only by example).
- **includeCompensation=true is sent:** the recorder runs the connector's own `list_postings`, so only this way
  do the first fixtures contain compensation for the salary slice. It costs no extra request, and switching the
  parameter later would change every raw payload (a new `raw_posting` row and `content_hash` for every Ashby
  posting on the next crawl). Until mapped, compensation lives only in the raw store.
- **Other mapping choices:** `workplaceType` (`OnSite`, `Remote`, `Hybrid`, case-insensitive) sets
  `remote_policy`; when it is missing or unknown, `isRemote: false` means `ONSITE` and anything else `UNKNOWN`,
  because `isRemote` is true for Remote and Hybrid alike. `employmentType` (`FullTime`, `PartTime`, `Intern`,
  `Contract`, `Temporary`) maps by exact case-insensitive match; other values leave `employment_types` empty.
  Locations come from `location` and `secondaryLocations[].location`, de-duplicated, without a country, because
  the `addressCountry` format is undocumented; `address.postalAddress` is not mapped.

Recorded 2026-12-05 by the maintainers: first Ashby recording session.

- **Session:** boards `n8n` and `linear` plus one unknown-board probe (`jobman-probe-nonexistent`), 3 requests, no
  retries, recorded with `jobman fixtures record --dev`. Both fixtures are trimmed to 6 postings (n8n 6 of 87,
  linear 6 of 30), whole postings removed only; see `tests_jobman/fixtures/README.md`.
- **`id` confirmed present** on every job, although the docs' field table omits it. This resolves the M2d "item id
  unconfirmed" point; no connector change.
- **Unknown board answers 404.** This resolves the M2d unknown-board point: `BoardNotFoundError` is raised and
  `BOARD_GONE` works for Ashby targets.
- **Compensation:**
  - `compensation` is a per-job object (not top-level as the docs' example shows) and is present on every job.
  - Tiers can be empty even when `shouldDisplayCompensationOnJobPostings` is true (Linear's Deal Desk).
  - A "Total OTE" figure is typed `Salary` (n8n's US East Coast solutions engineer, next to Commission and
    EquityCashValue components). This is input for the salary slice; salary mapping stays deferred.
- **Country:** `addressCountry` holds country names and regions ("Germany", "European Union"), not ISO codes, so
  `Location.country` stays unmapped until geocoding (M4).
- **publishedAt** remains open as recorded in the M2d block; one recording cannot settle it.
- **Tests:** `test_ashby.py` replays both recordings through the connector. The scrub-to-itself check now covers
  every committed fixture file (`test_scrub.py` globs `tests_jobman/fixtures/**/*.json` and asserts that at least
  6 files are found), so new fixtures are checked without editing a list.

Recorded 2026-12-06 by the maintainers: terms check Recruitee.

- **Terms check, Recruitee blocked for M2:** the official Careers Site API docs
  (https://docs.recruitee.com/reference/authentication-1) require an `X-Careers-Sites-Token` header from
  10 February 2027; calls without it return 401. Tokens are generated by a user inside the employer's own
  Recruitee account and cover that single account only, so a third party cannot obtain one. The keyless
  `GET https://{slug}.recruitee.com/api/offers/` works today but has a published end date, so no connector is
  built and no fixtures are recorded. Tellent's Terms & Conditions (Product Specific Terms 2.9) say the Careers
  Site is intended to give the public a list of job opportunities, but do not mention the API, automated access
  or rate limits. Recruitee is dropped from M2 scope; ADR 0003 and the M2 Scope text are not edited.
- **Open point:** the docs exclude the XML offer feed from the token's scope. Whether that feed remains keyless
  after 10 February 2027 is not documented; re-check only if Recruitee coverage becomes a requirement.

Recorded 2026-12-06 by the maintainers for M2 slice M2e (Workable).

- **Terms check, Workable to_verify:** the official jobs endpoint docs document a keyless
  `GET https://www.workable.com/api/accounts/{subdomain}` (empty security, no authentication), and
  help.workable.com (article 4903195036183) calls it one of the "alternate public endpoints" for job information
  with a general limit of 10 requests per 10 seconds; our 1 request/second per host group is within it. Workable's
  Terms and Conditions (https://workable.com/terms) bind Workable, Customers and their Users only and contain no
  clause on public job endpoints, scraping, crawling or automated access. Nothing grants third-party read
  permission, so the source stays `to_verify`: recording and development with `--dev` only, no scheduled runs.
  Path to verified: written confirmation from Workable, or an explicit statement in their docs, that third parties
  may read the endpoint. URL: https://workable.readme.io/reference/jobs-1.
- **Documented URL only:** the connector calls `https://www.workable.com/api/accounts/{subdomain}`. The
  prototype's `apply.workable.com/api/v1/widget/accounts/{slug}` is undocumented and is not used.
- **details=true is always sent:** each job's `description` then comes in the listing, so `fetch_detail` returns
  `None` and one request covers the board (no pagination is documented). Switching the parameter later would
  change every raw payload (a new `raw_posting` row and `content_hash` for every Workable posting).
- **shortcode as id:** the docs document no `id` field. The external id is `shortcode`, read by a private helper in
  `workable.py` with `item_id`'s rules but string only (non-empty after stripping; bool, numbers and other types
  rejected), with no fallback to `id` or `code`; `base.py` is unchanged. An item without a valid shortcode makes
  the listing incomplete and logs `listing_item_without_id`. Duplicate shortcodes get no special handling: ingest
  stores both items in order, identical payloads collapse to one `raw_posting` row, and the later item's content
  wins on the posting.
- **Mapping choices:**
  - `workplace_type` (`on_site`, `hybrid`, `remote`, case-insensitive exact match) sets `remote_policy`; missing or
    other values give `UNKNOWN`. `telecommuting` is not used, because the docs do not say whether `hybrid`
    corresponds to `true` or `false`, so neither value is conclusive.
  - `employment_type` is not mapped (`employment_types` stays empty) because the docs list no values; the raw value
    stays in the raw store.
  - `city`, `state`, `country` (non-empty strings, in that order) form one `Location.raw`; `country` is not mapped
    to ISO because its format is undocumented.
  - `published_on` maps to `date_posted` per ADR 0002; naive values are read as UTC. `created_at` (creation in the
    editor, neither first publication nor an edit) is not mapped and is not a fallback.
  - `url` maps to `url`, `application_url` to `apply_url`: the docs describe `url` as the application form and
    `application_url` as the job page, which reads inverted against the field names and against `shortlink`
    ("short job page URL"). If the recording shows the docs are right, the two are swapped and
    `normalizer_version` is bumped.
  - Salary is not mapped (none documented). The employer is `--company`, else the board token: the account `name`
    is top-level, outside the per-job payload `normalize()` reads.
- **Open points for the recording session:**
  - `shortcode` presence on every job and uniqueness within a board.
  - Unknown-board behaviour: the docs give 404 with `{"error": "not-found"}`; a third-party source says the URL
    redirects to apply.workable.com (unverified). The connector maps 404 to `BoardNotFoundError`; a 200 with an
    empty `jobs` list would leave the empty-listing safeguard as the only guard, as noted for Ashby.
  - `url` vs `application_url`: which one is the job page.
  - `employment_type` values, for a mapping table.
  - `published_on` and `created_at` format and time zone.
  - `country` (and `state`) format.
  - `workplace_type` coverage across jobs and its relation to `telecommuting`.
  - Whether the account `name` should become the employer name (it would need to reach `normalize()` in a way that
    survives renormalization from the raw store).

Recorded 2026-12-08 by the maintainers: first Workable recording session.

- **Session:** boards `huggingface` and `prosapient` plus one unknown-board probe (`jobman-probe-nonexistent`),
  3 requests, no retries, recorded with `jobman fixtures record --dev` (terms are `to_verify`). Both fixtures are
  trimmed to 6 postings (huggingface 6 of 9, prosapient 6 of 21), whole postings removed only; see
  `tests_jobman/fixtures/README.md`.
- **Resolved points:**
  - Unknown board answers 404, so `BoardNotFoundError` is raised and `BOARD_GONE` works for Workable targets.
  - `shortcode` is present and unique on 30 of 30 recorded postings; there is no `id` field and `code` is always
    `""`. The shortcode-as-id decision stands.
  - `url` vs `application_url`: on all 30, `url` equals `shortlink` (`https://apply.workable.com/j/<shortcode>`) and
    `application_url` is `url` + `/apply`. The docs' descriptions of the two fields are inverted; the connector's
    mapping (`url` to `url`, `application_url` to `apply_url`) is confirmed, no change.
  - Redirect: the `http_request` log line shows host `apply.workable.com` for the `www.workable.com` URL, consistent
    with a redirect that the existing client follows.
  - Dates: `published_on` and `created_at` are date-only strings (`YYYY-MM-DD`) on all 30, read as 00:00 UTC.
    `created_at` differs from `published_on` on 11 of 30 (e.g. Hugging Face Wild Card: published 2024-10-17,
    created 2022-10-19), so it stays unmapped and is never a fallback for `date_posted`.
- **Findings:**
  - `workplace_type` is absent on all 30 postings although documented, so `remote_policy` is `UNKNOWN` for every
    Workable posting.
  - `telecommuting` is true on 9 of 9 huggingface postings (titles say Remote) and on 1 of 21 prosapient postings
    (4D7938CC55), false on the other 20; it is not used. proSapient 456DD3DA39 (Toronto) is a hybrid role recorded
    with `telecommuting` false (its description says "Hybrid Model – In Office Mon/Tues/Thurs"), which supports
    leaving `telecommuting` unused.
  - Maintainer check: the public page of 4D7938CC55 (`telecommuting` true) shows the label "Remote" (checked
    2026-12-08). Together with the 9 Hugging Face postings titled Remote (all `telecommuting` true),
    `telecommuting` true matched Remote in every case checked, and `telecommuting` false is not On-site (Toronto is
    Hybrid). The mapping is unchanged in this slice.
  - `employment_type` values seen: "Full-time" and "" (empty, 2 of 21 on prosapient) only.
  - Each posting carries an undocumented `locations` array (`country`, `countryCode` as ISO code, `city`, `region`,
    `hidden`), plus undocumented `education`, `experience`, `function` and `industry` fields.
  - The top-level `city`/`state` may still carry a hidden location (huggingface 2EC9909936 shows New York) or be
    empty (DB4D7C0EC8 and 2F83B48969: country France only).
  - `country` and `state` hold names, not ISO codes; for Lisbon, `state` equals `city`.
  - The account `name` differs from the board token ("Hugging Face" for `huggingface`, "proSapient" for
    `prosapient`).
- **Open points (still open):**
  - `workplace_type` coverage on other boards, and the relation of `telecommuting` to the Remote / Hybrid / On-site
    label on the public pages. A follow-up slice may map `telecommuting` true to `REMOTE` once more boards are
    checked.
  - A mapping table for `employment_type`.
  - ISO country from `locations[].countryCode` (M4).
  - Whether the account `name` should become the employer name.
  - `published_on` semantics: whether it changes when an employer re-publishes needs two crawls of the same board,
    as for Ashby's `publishedAt`.
- **Tests:** `test_workable.py` replays both recordings through the connector. `test_scrub.py` already globs every
  committed fixture JSON, so the new files are checked without editing it.
