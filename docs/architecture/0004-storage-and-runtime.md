# ADR 0004: Storage, runtime and deployment

- Status: Proposed (deployment target: **decision needed**)
- Date: 2026-11-29
- Related: [0001 ingestion architecture](0001-ingestion-architecture.md), [0002 canonical job model](0002-canonical-job-model.md), [0003 source strategy](0003-source-strategy.md)

## Context

The prototype stores everything in one SQLite file with ad-hoc `ALTER TABLE` migrations, runs once a day from
a local scheduler, retries HTTP 429/5xx twice with a fixed 3 s/6 s delay, serialises Workday behind a lock,
and logs to `run.log` and a `runs` table. That is right for one user on a laptop and wrong for a public
service with many sources, concurrent workers and real users.

Constraints: Python 3.12, SQLAlchemy 2 + Alembic, minimal running cost (student budget), EU data residency
preferred for GDPR, one developer operating it. Expected volume (ADR 0001): up to ~20,000 crawl targets and
~500,000 open postings. At ~5 KB of text per posting plus raw payloads, that is a few GB, well within a
single small Postgres.

## Decision

### Database: PostgreSQL

- PostgreSQL (version 16 or 17, whichever the chosen host offers), accessed through SQLAlchemy 2 (sync
  engine, `psycopg` 3 driver). Schema changes only through Alembic migrations, reviewed like code.
- `pgvector` is **reserved** for the matching milestone: not installed now, but the hosting choice must support
  it (both options below do; to verify for the exact managed version).
- All timestamps `timestamptz` (UTC). Enums stored as `text` with `CHECK` constraints (easier to evolve than
  Postgres enum types).

Core tables (ingestion):

| Table | Purpose | Key columns |
|---|---|---|
| `source` | One row per connector | `id`, `tier`, `snapshot` (FULL/PARTIAL), `enabled`, `terms_status`, `terms_url`, `terms_checked_at`, `ttl_days` |
| `company` | Canonical employer | `id`, `name`, `normalized_name`, `country`, `website_domain` |
| `company_alias`, `company_domain` | Name variants and domains for resolution | `company_id`, `value` (unique) |
| `crawl_target` | Schedulable unit (board, query, feed); also the scheduling queue | `id`, `source_id`, `kind`, `key`, `params jsonb`, `company_id`, `status`, `next_fetch_at`, `interval_s`, `lease_until`, `leased_by`, `consecutive_failures`, `last_success_at`, `last_complete_at`, `etag`, `last_modified`, unique (`source_id`, `key`) |
| `fetch_run` | One crawl of one target | `id`, `crawl_target_id`, `started_at`, `finished_at`, `outcome`, `complete`, `http_requests`, `http_errors`, `items_seen`, `new`, `changed`, `missing`, `closed`, `parse_errors`, `error_class`, `error_detail` |
| `raw_posting` | Source payloads, one row per distinct content | `id`, `source_id`, `namespace`, `external_id`, `content_hash`, `payload jsonb` or `payload_text`, `first_fetched_at`, `last_fetched_at`; unique (`source_id`, `namespace`, `external_id`, `content_hash`) |
| `posting` | `PostingRecord` (ADR 0002) | `id` (UUIDv5), `posting_key` unique, structured columns, `locations jsonb`, `status`, lifecycle columns, `content_hash`, `normalizer_version`, `raw_posting_id`, `simhash bigint` |
| `job`, `job_posting` | Dedup clusters and audited links | `job.id`, `representative_posting_id`, `status`; `job_posting(job_id, posting_id, method, score, decided_at)` |
| `geonames_place`, `geocode_cache` | Local geocoding reference data and cache | |
| `task` | Generic one-off work queue | `id`, `kind`, `payload jsonb`, `run_after`, `lease_until`, `attempts`, `last_error`, `dedup_key` unique |

### Raw payload retention and reprocessing

- `raw_posting` keeps a new row only when the payload's hash changes; repeated identical fetches only update
  `last_fetched_at`. Large text payloads are stored as `text` (Postgres compresses large values with TOAST).
- `jobman renormalize --source S [--since T]` reads the latest raw row per posting and re-runs
  `normalize → enrich → upsert` without network access. Because posting ids are UUIDv5 of the posting key and
  upserts compare `content_hash`, re-running is idempotent: a second run changes nothing.
- Retention (initial values, revisit with legal advice):
  - raw versions superseded by a newer version: deleted after 30 days;
  - raw and posting description text of `CLOSED` postings: deleted 180 days after `closed_at`; the remaining
    posting row keeps only non-personal metadata (title, company, location, dates, salary) for statistics;
  - `fetch_run` rows: 90 days, then aggregated into daily per-source counts;
  - logs: 14 days at the log sink.
  A daily `retention` task enforces this and logs counts deleted.

### GDPR

- Ingestion processes no user data. Job postings can still contain personal data of third parties (recruiter
  names, e-mail addresses, phone numbers in the description). The platform does not extract them into
  separate fields, does not build any profile of contact persons, keeps them only as part of the published
  posting text and deletes them with the retention rules above. Legal basis assumed: legitimate interest;
  to confirm with legal advice before launch, together with a record of processing activities.
- Recorded test fixtures are real postings: a fixture recorder replaces e-mail addresses and phone numbers
  with placeholders before files are committed; fixtures are reviewed before commit.
- Hosting in the EU (both options below offer EU regions). Log lines never contain secrets or user data.
- User data (accounts, CVs, applications) arrives in later milestones and gets its own retention ADR.

### Scheduling and queue: Postgres, no Redis

The `crawl_target` table is the schedule. A worker loop claims due targets:

```sql
UPDATE crawl_target SET lease_until = now() + interval '10 minutes', leased_by = :worker
WHERE id IN (
  SELECT id FROM crawl_target
  WHERE status = 'active' AND next_fetch_at <= now()
    AND (lease_until IS NULL OR lease_until < now())
  ORDER BY next_fetch_at
  LIMIT :batch
  FOR UPDATE SKIP LOCKED)
RETURNING id;
```

A crashed worker's targets become claimable again when the lease expires. After a crawl the worker sets
`next_fetch_at = now() + interval_s` (adaptive: shorter for boards that change often, longer for dormant ones,
bounded per source) or the backoff time after a failure, and clears the lease. The `task` table works the same
way for one-off work. A `jobman worker` process runs N threads; scheduling is a property of the data, so there
is no separate scheduler process to keep alive. Periodic maintenance (dedup pass, retention) is enqueued as
`task` rows with a `dedup_key` per period, so they run once even with several workers.

| Option | Pros | Cons | Verdict |
|---|---|---|---|
| Own tables + `FOR UPDATE SKIP LOCKED` (above) | No extra service; the schedule is ordinary data (queryable, joinable with health); ~200 lines of code we fully control and test | We own lease, retry and periodic logic | **Chosen** |
| Procrastinate (Postgres-based task library) | Mature, uses Postgres `LISTEN/NOTIFY` and locks, periodic tasks built in | Async-first API, its own schema and migrations, recurring per-target schedules still need our own table; licence and maintenance status to verify | Alternative if own code grows |
| PgQueuer | Small Postgres queue library | Async-first, younger project (maturity to verify) | Not chosen |
| Celery or RQ / Dramatiq + Redis | Very common, rich tooling | Extra always-on service (Redis) to run, secure and pay for; per-target schedules still live in Postgres | Rejected unless measured need |
| cron + one-shot CLI runs | Simplest | No parallelism control, no leases, poor failure handling at thousands of targets | Fine for M1 manual runs only |

### HTTP resilience

- **Rate limiting** per host group (`connector.host_group`, overridable per target, for example all
  `*.myworkdayjobs.com` share one bucket). Token bucket with per-source defaults from the `source` row
  (conservative, for example 1 request/second per host group, until official limits are verified). In-process
  across worker threads. When more than one worker process runs, each process gets an equal share of the
  budget (configured), avoiding a distributed limiter until needed.
- **Retries**: on connection errors, timeouts, 429 and 5xx; at most 3 attempts per request; exponential
  backoff with full jitter (base 2 s, cap 60 s); `Retry-After` is honoured and may postpone the whole target
  instead of blocking a thread. 4xx other than 408/429 are not retried. 404 on a board listing is a signal for
  the board lifecycle (ADR 0003), not an error to retry.
- **Circuit breaker** per host group: open after 5 consecutive failed requests or a failure rate above 50 %
  over the last 20 requests; while open, targets of that group are postponed (not failed) for a cooldown that
  doubles up to 1 hour; one trial request (half-open) closes it again. Breaker state is logged and shown in
  health output.
- **Per-target backoff**: `consecutive_failures` increases the next interval exponentially (cap 24 h); after 7
  days of failures a target is marked `failing` and leaves the schedule until reviewed or re-verified.
- **Conditional requests** with `ETag`/`Last-Modified` where the source supports them (to verify per source),
  saving bandwidth for unchanged boards.

### Idempotent re-ingestion

Every write is an upsert on a natural key: `crawl_target (source_id, key)`, `raw_posting (source_id,
namespace, external_id, content_hash)`, `posting (posting_key)`, `job_posting (job_id, posting_id)`,
`task (dedup_key)`. A crawl that is retried after a crash produces the same rows. Closed detection runs only at
the end of a crawl marked `complete`, inside the same transaction as the run's final counters.

### Observability

- **Logs**: `structlog` (or stdlib `logging` with a JSON formatter; decided in M1) writing JSON lines to
  stdout. Every line carries `source`, `crawl_target_id`, `fetch_run_id`, and for HTTP events `host_group`,
  `status`, `duration_ms`, `attempt`. Errors log the exception class and context, never secrets.
- **Metrics in Postgres** first (no extra service): `fetch_run` rows plus a `source_health` view per source
  and host group over the last 24 h and 7 days: crawls ok/failed, success rate, median and p95 duration,
  last successful complete crawl, open postings, new/changed/closed counts, parse error rate, unresolved
  locations rate, breaker state, overdue targets (`next_fetch_at` older than 2 intervals).
- `jobman health` prints the view and exits non-zero when a configured threshold is breached, so a cron or
  uptime checker can alert. A dead-man's-switch ping after each worker cycle to a free monitoring service is
  optional (provider and free tier to verify). Prometheus/Grafana or Sentry are later options, not required.

### Deployment options

Both options run the same container image (`jobman`), configured only by environment variables
(12-factor), so moving between them is a data migration, not a rewrite.

**Option A: Azure Container Apps + Azure Database for PostgreSQL Flexible Server**

- Worker as a Container Apps **Job** on a schedule (for example every 10 minutes, runs until no target is
  due) rather than an always-on replica, to stay within or near the consumption free grant.
- PostgreSQL Flexible Server, Burstable B1ms tier, 32 GB storage, automated backups.
- Images in GitHub Container Registry (free for this use, to verify) instead of Azure Container Registry.
- Logs to Log Analytics (ingestion billed per GB; keep volume low).

**Option B: small EU VPS (Hetzner Cloud) with Docker Compose**

- One shared-vCPU instance (2 vCPU, 4 GB RAM, ~40 GB disk) in Germany or Finland running Compose services
  `postgres`, `worker` and later `api` behind Caddy for TLS.
- Nightly `pg_dump` to a Hetzner Storage Box or S3-compatible object storage, plus Hetzner's server backup
  option; restore tested in the deployment milestone.
- Updates via `docker compose pull && docker compose up -d` from CI (SSH deploy key) or manually.

**Estimated monthly cost** (all figures are rough estimates from memory, **to verify** on the official pricing
pages and calculators before deciding; prices change and vary by region):

| Item | Option A: Azure | Option B: Hetzner |
|---|---|---|
| Compute | Container Apps consumption: free monthly grant (to verify amounts), scheduled jobs likely within or near it: €0–10 | Shared 2 vCPU / 4 GB instance: roughly €4–8 |
| Database | PostgreSQL Flexible Server B1ms + 32 GB storage: roughly €15–25 | Included in the instance |
| Backups | Included in Flexible Server (7 days default, to verify) | Server backups (~20 % of instance price, to verify) + Storage Box roughly €3–4 |
| Logs / monitoring | Log Analytics ingestion: €0–5 at low volume (to verify free allowance) | Included (logs on disk) |
| Registry | GHCR: €0 (to verify) | GHCR: €0 (to verify) |
| **Total** | **roughly €20–40 per month**, possibly covered for a while by student credits (Azure for Students offer and amount to verify) or a 12-month free tier for new accounts (to verify) | **roughly €8–15 per month** |

| Criterion | Option A: Azure | Option B: Hetzner |
|---|---|---|
| Cost after credits | Higher | Lowest |
| Operations | Managed Postgres (patches, backups, HA options); more cloud configuration (networking, identities, Log Analytics) | We patch the OS and Postgres, run and test backups ourselves |
| Scaling | Scale workers horizontally, upgrade database tier with a click | Resize the server; later split database to its own server |
| Learning / CV value | Azure skills valued by employers | Plain Linux, Docker, Postgres skills |
| Lock-in | Moderate (Container Apps, Log Analytics) | Low |
| GDPR / EU region | EU regions available | EU data centres (DE, FI) |

**Recommendation:** start on **Option B (Hetzner + Docker Compose)** for M1–M8: lowest cost, simplest mental
model, everything in one place, and the image stays portable. Choose Option A instead if student credits cover
it for the expected period and managed backups/patching are worth more than the cost difference, or once real
users make managed high availability necessary. **Decision needed** (owner: maintainers) before the deployment
milestone (M8); nothing before M8 depends on it, since development uses Postgres in Docker locally and in CI.

## Alternatives considered

- **Stay on SQLite.** Zero cost, but no concurrent writers across processes, no `SKIP LOCKED`, no pgvector,
  weak for multi-tenant. Rejected.
- **Document database (MongoDB) for raw payloads.** Flexible, but Postgres `jsonb` covers raw storage and keeps
  one system. Rejected.
- **Object storage for raw payloads.** Cheaper per GB at large scale; unnecessary at a few GB and makes
  reprocessing joins harder. Revisit if raw data exceeds tens of GB.
- **Serverless functions per source** (Azure Functions, AWS Lambda). Cheap when idle, but timeouts and cold
  starts complicate long crawls and shared rate limits. Rejected.
- **Managed Postgres elsewhere** (Neon, Supabase free tiers). Attractive for cost; free-tier limits,
  suspension behaviour and region options to verify. Possible substitute for the database in either option.

## Consequences

- One database to operate and back up; schema discipline through Alembic from day one.
- Queue and schedule logic are our own code and need thorough tests (lease expiry, concurrent claims, crash
  recovery) with a real Postgres in CI.
- Health is visible with plain SQL and a CLI, without paying for monitoring services.
- Retention and GDPR rules are enforced by a scheduled task, not by convention.

## Open questions

- Deployment target: **decision needed** (Option A vs B), and whether student credits are available.
- Retention periods and legal basis: confirm with legal advice before public launch.
- Per-source rate limits: replace conservative defaults with verified official limits.
- Postgres major version: depends on the host's offering (managed Azure versions and pgvector support to
  verify).
- Log library: `structlog` vs stdlib JSON formatter, decided in M1.
