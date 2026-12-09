# Recorded connector fixtures

Real listing responses from public ATS board APIs, used by the connector and ingest tests (replayed with
respx; tests never touch the network). Recorded in one confirmed recording session (ROADMAP, Decisions).

- Recording date: 2026-11-29.
- Client: `jobman.http.HttpClient`, User-Agent `JobMan/0.1 (+https://github.com/k0zachok/japply)`; one request
  per board, retries allowed up to one (none were needed, every board answered 200 on the first request).
- Every file keeps the response's top-level structure (Greenhouse: an object with `jobs` and `meta`; Lever: a
  list). Trimming removed whole postings only; each kept posting is byte-identical to the recorded JSON after
  scrubbing. Files are re-serialized with 2-space indentation and UTF-8 (`ensure_ascii=False`).
- Greenhouse `meta.total` is the board's total at recording time, not the number of postings in the file.
- Ashby was recorded in a second confirmed recording session on 2026-12-05 with `jobman fixtures record --dev`
  (Ashby's terms are `to_verify`): one request per board, no retries (both boards answered 200 on the first
  request). One extra request to an unknown board (`jobman-probe-nonexistent`) answered 404 and was not saved.
  Ashby files keep the response's top-level object with `jobs` and `apiVersion`; trimming removed whole postings
  only.
- Workable was recorded in a third confirmed recording session on 2026-12-08 with `jobman fixtures record --dev`
  (Workable's terms are `to_verify`): one request per board, no retries (both boards answered 200 on the first
  request). One extra request to an unknown board (`jobman-probe-nonexistent`) answered 404 and was not saved.
  Workable files keep the response's top-level object with `name`, `description` and `jobs`; trimming removed whole
  postings only.

| File | Request | Host | Postings |
|---|---|---|---|
| `greenhouse/bitmovin.json` | `GET https://boards-api.greenhouse.io/v1/boards/bitmovin/jobs?content=true` | boards-api.greenhouse.io | trimmed to 6 of 12 postings, whole postings removed only |
| `greenhouse/storyblok.json` | `GET https://boards-api.greenhouse.io/v1/boards/storyblok/jobs?content=true` | boards-api.greenhouse.io | trimmed to 6 of 11 postings, whole postings removed only |
| `lever/spotify.json` | `GET https://api.lever.co/v0/postings/spotify?mode=json` | api.lever.co (US) | trimmed to 6 of 98 postings, whole postings removed only |
| `lever/unzer.json` | `GET https://api.eu.lever.co/v0/postings/unzer?mode=json` | api.eu.lever.co (EU) | trimmed to 6 of 16 postings, whole postings removed only |
| `ashby/n8n.json` | `GET https://api.ashbyhq.com/posting-api/job-board/n8n?includeCompensation=true` | api.ashbyhq.com | trimmed to 6 of 87 postings, whole postings removed only |
| `ashby/linear.json` | `GET https://api.ashbyhq.com/posting-api/job-board/linear?includeCompensation=true` | api.ashbyhq.com | trimmed to 6 of 30 postings, whole postings removed only |
| `workable/huggingface.json` | `GET https://www.workable.com/api/accounts/huggingface?details=true` | www.workable.com (answered via apply.workable.com per the log) | trimmed to 6 of 9 postings, whole postings removed only |
| `workable/prosapient.json` | `GET https://www.workable.com/api/accounts/prosapient?details=true` | www.workable.com (answered via apply.workable.com per the log) | trimmed to 6 of 21 postings, whole postings removed only |

Why these postings were kept:

- bitmovin: the three multi-city `location.name` strings ("Vienna; Klagenfurt; Berlin", "Vienna; Klagenfurt"),
  "United States; " with a trailing separator, and two ordinary postings.
- storyblok: six postings across departments, all containing the redacted accessibility mailto.
- spotify: the only posting with `salaryRange`, three multi-location postings, "Permanent" and "Short Term"
  commitments, postings without commitment, and a plain single-location posting.
- unzer: EU host board; hybrid and onsite, full-time and part-time, AT/DE/DK/LU, an m/w/d title, and the
  non-place location "Some Unzer Locations".
- n8n: the Remote Europe solutions engineer with 32 `secondaryLocations`; the US East Coast solutions engineer
  with populated OTE compensation (Salary, Commission and EquityCashValue components); Head of Product Design
  with populated compensation; the "GTM (German-speaking) Talent Pool" pseudo-posting; Product Design Manager
  (plain, no compensation); and Sales Development Representative DACH (Hybrid, Berlin).
- linear: "Senior / Staff Product Engineer" in Europe and in North America (same title, two locations); Product
  Marketing Manager (London, with compensation); Product Support Specialist APAC (Australia, one secondary
  location); Deal Desk (`shouldDisplayCompensationOnJobPostings` true but no tiers); and Account Executive,
  Enterprise (Singapore, Hybrid).
- huggingface: Open-Source Machine Learning Engineer in Paris (81B46579FE, function Engineering, visible location)
  and in New York (19A136F8E2): same description, titles differ only by the region suffix (EMEA Remote / US
  Remote); the Senior Open-Source Python Engineer (DB4D7C0EC8, France only, hidden location, longest description,
  with links); the Bot Detection engineer pair, 2F83B48969 (France only, hidden location) and 2EC9909936 (New York,
  hidden location that still carries a city): same description, titles differ only by the region suffix (EMEA
  Remote / US Remote); and Wild Card (0BD8C06DB3, United States only, published 2024-10-17 but created 2022-10-19,
  short description).
- prosapient: Client Services Associate (Entry Level - 2027 Start) in London (019A1441E6) and in Lisbon (51ECCE7D5E,
  same title, state equal to the city); the Dutch Speaking title style (940864A6AD, London); Toronto (456DD3DA39,
  Ontario, Canada, longest description, function Customer Service); Commercial Development Executive (3BCC510385,
  empty `employment_type`, London); and Search & AI Retrieval Lead (4D7938CC55, `telecommuting` true, Tech &
  Product, created 2026-03-16 long before its publication on 2026-09-28).

## Scrubbing

Applied to every string value of the recorded JSON before anything was written to this directory:

- E-mail addresses (regex `[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}`) replaced with
  `redacted@example.invalid`. Found: one team mailbox (`talent.acquisition@…`) in every storyblok posting,
  including its `mailto:` link. The phrase "an email address ending in @storyblok.com" is a domain, not an
  address, and stays.
- Phone numbers (international `+`/`00` prefixes and grouped national numbers) replaced with
  `+00 000 000000`. Found: none. Regex (`jobman.fixtures.scrub.PHONE_RE`):
  `(?<![\w/=&?#.+-])(?=\+?(?:[ ()./-]{0,2}\d){8})(?:\+[1-9]\d{7,14}|(?:\+|00)[1-9]\d{0,2}(?:[ .-]?\(\d{1,4}\)\d{0,8})?(?:[ ./-]\d{1,8}){1,5}|\(?0[1-9]\d{0,4}\)?[ /-]\d{3,8}(?:[ -]\d{2,8}){0,3})(?![\w/-])`.
  It never matches ISO dates and timestamps, numeric ids, UUIDs, ids inside URLs, salary amounts or year
  ranges (tests in `tests_jobman/test_scrub.py`). Placeholders already present are neither changed nor counted.
- Recruiter and contact names: reviewed by hand (searches for contact, Ansprechpartner, recruiter, hiring
  manager, talent acquisition, LinkedIn/XING profile links, plus the structured `metadata`, `offices` and
  `data_compliance` fields). Only roles are mentioned ("a TA Partner", "Your recruiter"); no person is named,
  so nothing was removed.
- Ashby findings: `linear.json` contained one mailbox, replaced in every posting three times (a `mailto:` href,
  its link text and a "suspicious messages can be reported to" line), 18 replacements over the 6 postings.
  `n8n.json` contained no e-mail address. The phrase "an @linear.app" is a domain, not an address, and stays.
  No phone numbers in either file. No person is named: n8n mentions "our recruiter" and "the hiring manager" only
  as roles.
- Workable findings: no e-mail addresses (0) and no phone numbers (0) in either file; no person is named. The only
  occurrence of "contact" is "experts you contact" (proSapient 456DD3DA39). Links: proSapient links are its own
  Notion pages; Hugging Face links are its own sites (huggingface.co, gradio.dev) and public open-source
  repositories on GitHub. One repository path contains a GitHub owner handle (`Kludex/starlette`), a public project
  path and not a contact; it is kept unchanged because trimming removes whole postings only.

Re-recording follows the same rule: only in a confirmed recording session, then the same scrubbing and review
before files are saved here.
