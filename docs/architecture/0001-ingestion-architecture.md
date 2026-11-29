# ADR 0001: Job ingestion architecture

- Status: Proposed
- Date: 2026-11-29
- Related: [0002 canonical job model](0002-canonical-job-model.md), [0003 source strategy](0003-source-strategy.md), [0004 storage and runtime](0004-storage-and-runtime.md), [ROADMAP](ROADMAP.md)

## Context

JobMan is moving from a single-user local prototype (`jobpilot/`) to a public, multi-tenant, international
product. The first thing the product needs is a job ingestion backbone that gets more jobs, better data and
fresher postings, worldwide, and keeps working when individual sources break.

The prototype keeps running untouched while the new platform is built beside it in `src/jobman/` (strangler
pattern, see `CLAUDE.md`). The prototype is the reference for domain knowledge. What it does today, and what
that teaches:

| Area | What `jobpilot/` does today | Lesson for the platform |
|---|---|---|
| Source registry | `sources.REGISTRY` maps a name to a generator of `Job`. One function per source; ATS boards share `ats_jobs(ats, slug)`. | Keep the plug-in idea, but split *fetch* (network) from *normalize* (pure function) so normalization can be re-run without the network. |
| Two kinds of sources | Company ATS boards (Greenhouse, Lever, Ashby, SmartRecruiters, Personio, Workable, Recruitee, Workday, d.vinci, onlyfy) and keyword/feed sources (Adzuna, karriere.at, Arbeitnow, Himalayas, Jobicy, RemoteOK, Remotive, WWR RSS, generic RSS, alert e-mails). | A board returns the **full snapshot** of a company's open jobs, so absence means "probably closed". A search/feed returns a **partial view**, so absence means nothing. The architecture must know which is which. |
| Board addressing quirks | Lever has a US and an EU API host (`api.lever.co`, `api.eu.lever.co`); Personio serves `.de` or `.com`; SmartRecruiters can be filtered by country (`slug@at`); Workday needs `tenant.wdN/site`; d.vinci is addressed by the career site's own host. | A board is not just a slug: it has a token, an optional host/region and parameters. Model it as a structured `crawl_target`, not a string. |
| List vs detail | SmartRecruiters and Workday list endpoints have no description; onlyfy and karriere.at need a page fetch per job. The prototype passes a `known` id set so detail pages are fetched only for new jobs, and caps detail fetches per run (`max_new_per_run`). | Detail fetching is the expensive part. Fetch detail only for new or changed postings, with a per-target budget. |
| Truncated listings | Workday is paged only up to offset 200; karriere.at stops on HTTP 410; Arbeitnow stops after 250 known jobs in a row. | A listing can be incomplete on purpose. A crawl must record whether it saw the complete snapshot; closure may only be inferred from complete snapshots. |
| Shared hosts | All Workday boards share one host family and answer 429 when hit in parallel; the prototype serialises Workday behind a lock and retries after 20 s, 40 s. | Rate limits belong to a **host group**, not to a company. Rate limiting and backoff are central services, not per-connector code. |
| Failure isolation | One broken board must not stop the rest (`companies()` collects errors); every source run writes a `runs` row (fetched, new, error). | Keep per-target isolation and per-run records; extend them into health metrics and a circuit breaker. |
| Normalization | `strip_html` unescapes twice (some APIs double-escape), keeps list items and paragraphs; `to_iso` accepts unix seconds/ms, ISO 8601, RFC 822 and assumes UTC for naive values. Location, salary, employment type and remote are free text (`"Remote — Europe"`, `"3.200–4.000 €"`). | Keep the robust text and date helpers. Replace free-text fields with structured, international fields (ADR 0002). Formatting salary into a string lost the numbers, currency and period. |
| JSON-LD | `importer.job_from_page` extracts schema.org `JobPosting` from any page, walking nested `@graph` lists. | schema.org `JobPosting` is the lingua franca of job data; align the canonical model with it and build a generic JSON-LD connector for employer career pages. |
| Dedup | `id = source:ext_id`; `dedup_key = norm(company)|norm(title)` (gender markers like `(m/w/d)` removed); keep the longest description; triage adds a fuzzy pass because "ADMIRAL" and "ADMIRAL Technologies" are the same employer. | Exact company+title without location wrongly merges the same role in two cities, and company spellings vary. Dedup needs company canonicalisation, location in the key, and a near-duplicate pass on description (ADR 0002). |
| Lifecycle | `first_seen`, `last_seen` are tracked; nothing ever closes; old jobs are hidden by `max_age_days` on `posted_at`. | Add explicit closed detection. |
| Discovery | `discover "Company"` builds slug candidates (legal suffix removal, umlaut transliteration, joined/dashed/underscored variants) and probes every ATS. | Probing works but is slow and can match the wrong company with the same slug. Prefer detection from observed URLs and career pages; probe last, verify the company name. |
| Data minimisation | Jobs filtered out for location get their description deleted. | Store only what is needed, with documented retention (ADR 0004). |

Scale assumption for the design (to validate, see Open questions): 5,000 to 20,000 crawl targets, 100,000 to
500,000 open postings, every board refreshed at least daily, busy boards every few hours, on a single small
server and a student budget.

## Decision

Ingestion is a pipeline of small, separately testable components around one Postgres database. Network access
is confined to connectors; everything after the raw store is a pure, re-runnable transformation.

```mermaid
flowchart LR
    subgraph Discovery
        SEED[Seed lists<br/>config companies, imports] --> REG
        OBS[ATS URLs observed<br/>in ingested postings] --> DET
        DET[ATS detector<br/>URL patterns, page fingerprints,<br/>slug probing] --> REG
        REG[(Company registry<br/>company, crawl_target)]
    end

    subgraph Runtime
        SCH[Scheduler<br/>next_fetch_at, leases] --> WRK[Worker]
        WRK --> HTTP[HTTP layer<br/>host-group rate limit,<br/>retries, circuit breaker]
        HTTP --> CON[Source connectors<br/>list + detail]
    end

    REG --> SCH
    CON --> RAW[(Raw store<br/>raw_posting)]
    RAW --> NORM[Normalizer<br/>pure, versioned]
    NORM --> ENR[Enrichment<br/>location, geocode, language,<br/>salary, type, remote]
    ENR --> UPS[Posting upsert<br/>lifecycle, closed detection]
    UPS --> DED[Dedup<br/>exact keys, near-duplicate]
    DED --> DB[(posting, job)]
    UPS --> OBS

    WRK --> MET[(fetch_run,<br/>source health)]
    HTTP --> LOG[Structured logs]
```

### Components

1. **Company registry** (`company`, `company_alias`, `company_domain`, `crawl_target` tables). A *crawl target*
   is one schedulable unit of fetching: an ATS board of one company (`kind = board`), a query partition of a
   search API (`kind = query`, for example "Adzuna, country AT, page window"), or a feed URL (`kind = feed`).
   Each target has a source, a key (token, host, parameters), an optional company, a status and schedule
   fields. Details in ADR 0003 (discovery) and ADR 0004 (schema).

2. **ATS discovery** turns companies and URLs into verified board targets: URL pattern matching on every
   apply URL seen during ingestion (snowballing), career page fingerprinting, and slug probing with a budget as
   last resort. A board is only activated after verification (it answers, and the employer name matches).
   ADR 0003.

3. **Source connectors.** One module per source under `src/jobman/connectors/`. A connector declares static
   capabilities and implements two network operations and one pure function:

   ```python
   class Connector(Protocol):
       source: ClassVar[SourceId]               # "greenhouse", "lever", ...
       snapshot: ClassVar[Snapshot]             # FULL (board lists all open jobs) or PARTIAL (search/feed)
       id_scope: ClassVar[IdScope]              # BOARD (ids unique per board) or SOURCE (globally unique)
       host_group: ClassVar[str]                # rate-limit key, e.g. "myworkdayjobs.com"
       normalizer_version: ClassVar[int]

       def list_postings(self, target: CrawlTarget, http: HttpClient) -> ListingResult: ...
       def fetch_detail(self, target: CrawlTarget, ref: PostingRef, http: HttpClient) -> RawPayload | None: ...
       def normalize(self, raw: RawPosting) -> JobPosting: ...   # pure, no I/O
   ```

   `ListingResult` carries the raw items and `complete: bool`. A connector sets `complete = False` whenever it
   stops early (page cap, budget, error mid-pagination). `fetch_detail` returns `None` for connectors whose
   listing is already complete per posting. Connectors never write to the database and never sleep; pacing is
   the HTTP layer's job.

4. **HTTP layer** (`src/jobman/http/`): one `httpx.Client` wrapper used by every connector. It owns the User
   Agent (product name and a contact URL, no personal data), timeouts, gzip, conditional requests
   (`ETag`/`If-None-Match`, `Last-Modified`) where sources support them, per-host-group rate limiting,
   retries with exponential backoff and jitter for 429/5xx/timeouts (honouring `Retry-After`), and a
   per-host-group circuit breaker. ADR 0004.

5. **Raw store** (`raw_posting`): the source payload exactly as received (JSON as `jsonb`, XML/HTML as text),
   keyed by source, namespace, external id and content hash. A new row is written only when the payload
   changes. It lets us fix a normalizer and reprocess without refetching, and debug what a source actually
   sent. Retention in ADR 0004.

6. **Normalizer**: the connector's pure `normalize(raw) -> JobPosting` plus shared helpers (HTML to text,
   date parsing, URL canonicalisation). Output is the canonical model of ADR 0002. Every stored posting
   records the `normalizer_version` that produced it; `jobman renormalize --source X` re-runs a source from
   the raw store when the version is bumped. Normalization failures are recorded per posting and never abort
   the crawl.

7. **Enrichment**: deterministic, local, cheap stages applied after normalization in the same unit of work:
   location parsing and geocoding against a local GeoNames table, description language detection, salary
   parsing from text when the source has no structured salary, employment type / program type / remote policy
   classification (porting the tested regexes of `jobpilot/match.py`), required-language extraction. No LLM
   in the ingestion path: it is slow, costs money and makes reprocessing non-deterministic. LLM-based
   enrichment, if ever needed, is a later, separate stage.

8. **Posting upsert and lifecycle**: insert or update `posting` by its stable key, update `last_seen_at`,
   compute `content_hash` to detect real changes, and run closed detection (ADR 0002): for `FULL` snapshot
   targets, a posting missing from two consecutive *complete* listings is closed; for `PARTIAL` sources,
   closure comes from `valid_through`, a TTL since `last_seen_at`, or an explicit detail check.

9. **Dedup**: exact cross-source keys on write (canonical apply URL; company + normalized title + location
   key), and a periodic near-duplicate pass on descriptions within company blocks. Result: `job` clusters that
   group `posting` rows, with every link recorded and reversible. ADR 0002.

10. **Scheduler and worker**: the `crawl_target` table *is* the schedule. Workers claim due targets with
    `SELECT ... FOR UPDATE SKIP LOCKED` and a lease, run the crawl, and set the next `next_fetch_at` from the
    target's adaptive interval and its failure backoff. A small generic `task` table, claimed the same way,
    carries one-off work (discovery probes, renormalize batches, dedup passes, retention). No Redis. ADR 0004.

11. **Storage**: PostgreSQL via SQLAlchemy 2 (sync engine, psycopg 3 driver) and Alembic migrations.
    `pgvector` is reserved for matching in a later milestone, not installed in M1.

12. **Observability**: structured JSON logs (one event per request, crawl and failure with source, target and
    run ids), a `fetch_run` row per crawl with counters, and a `source_health` view per source and host
    group (success rate, freshness, new/closed counts, parse error rate). `jobman health` prints it. ADR 0004.

### Concurrency model

Synchronous code throughout: `httpx.Client`, SQLAlchemy sync sessions, and concurrency from a fixed number of
worker threads (and later processes) claiming targets from Postgres. At the scale assumed above
(~20,000 targets, a few requests each per day) the total is in the order of 100,000 requests a day, about one
per second on average, which threads handle easily. Sync code is simpler to type-check with mypy strict, test
and debug. Async can be introduced later behind the `HttpClient` interface if measurements demand it.

### Package layout (src/jobman)

```
src/jobman/
  model/          canonical Pydantic models and enums (ADR 0002)
  connectors/     one module per source + registry
  http/           client wrapper, rate limiter, retry, circuit breaker
  normalize/      shared text, date, URL, salary, location helpers
  enrich/         geocoding, language, classification
  dedup/          keys, near-duplicate detection, clustering
  discovery/      ATS URL patterns, fingerprints, probing
  storage/        SQLAlchemy models, repositories, Alembic env
  runtime/        scheduler, worker, tasks
  observability/  logging setup, metrics queries
  cli.py          `jobman` command (ingest, renormalize, health, discover, worker)
```

New tests live in `tests_jobman/` (pytest), separate from `tests/` which belongs to the prototype's unittest
suite and must keep passing unchanged. Connector fixtures live in `tests_jobman/fixtures/<source>/`.

## Alternatives considered

- **Port `jobpilot/sources.py` as is into the new package.** Fast, but it mixes network, parsing and storage,
  has no structured fields and no completeness signal. Rejected; it stays the reference implementation.
- **Fetch and normalize in one step, no raw store.** Less storage, but every normalizer bug fix needs a full
  refetch (slow, impolite to sources, and some data is gone by then). Rejected.
- **Event-driven pipeline with a message broker (Kafka, RabbitMQ, Redis Streams) between stages.** Scales
  stages independently, but adds an always-on service, operational work and cost that the volume does not
  justify. Stages run in one unit of work per crawl; Postgres is the only stateful service. Revisit only if a
  single stage becomes a measured bottleneck.
- **Async (asyncio + httpx.AsyncClient + async SQLAlchemy).** Higher throughput per process; more complex
  testing and typing, and not needed at the assumed volume. Deferred, kept possible through the `HttpClient`
  abstraction.
- **Scrapy as the crawling framework.** Strong for HTML crawling, but most of our sources are JSON APIs; its
  Twisted runtime and item pipeline would shape the whole codebase. Rejected for now; could host the JSON-LD
  career-page crawler later if that grows.
- **LLM-based extraction in ingestion.** Flexible, but costly, slow and non-deterministic. Rejected for the
  ingestion path.

## Consequences

- Adding a source means one connector module, its fixtures and a registry entry; scheduling, rate limiting,
  storage, dedup and health come for free.
- Normalizer improvements are applied to history by `renormalize` without network traffic.
- Closure can be inferred safely only from complete board snapshots; partial sources rely on TTLs, which makes
  their freshness weaker. This pushes the source strategy towards direct ATS boards (ADR 0003).
- One Postgres instance is a single point of failure and the main scaling limit; acceptable for this stage,
  mitigated by backups (ADR 0004).
- The platform and the prototype run side by side with separate databases. Nothing in `jobpilot/` changes.

## Open questions

- Scale targets: how many countries, targets and postings must the first public release cover? The numbers
  above are working assumptions.
- Freshness target per tier (for example "ATS boards within 6 hours") once the product promise is defined.
- Should enrichment ever run asynchronously from ingestion (separate task) if geocoding or language detection
  becomes slow? Decide after measuring in M4.
