# Concierge beta: one workspace per user

`beta-run` builds a shortlist and application documents for one beta user. We send the results by hand.

## Workspace

```
users/<user_id>/              user_id: a-z, 0-9, _ and - only
  config.toml                 copy of users/config.example.toml, filled in
  cv.pdf | cv.docx            the user's CV (name set in [user] cv_file)
  jobpilot.db                 this user's postings and scores (created on the first run)
  cache/                      CV text and its translation
  cv_profile.txt              short CV profile used for scoring (rewritten when the CV changes)
  logs/<date>.log             what each run did
  output/<date>/              results of a run (<date>-2, -3 … for further runs that day)
    shortlist.md              rank, title, company, city, country, score, reason, apply link, source
    summary.json              counts per source and country, LLM calls, tokens, errors
    01-<company>-<title>/     cover_letter.docx, cv_tailored.docx (+ .txt / .md drafts)
```

Nothing is shared between users, and everything under `users/` except this README and the example config is
ignored by Git. Never commit CVs, databases, outputs or keys.

## Run

```bash
export JOBPILOT_BETA_API_KEY="…"        # billed key; required, never stored in a file
# optional, only if [sources.adzuna] is enabled:
export JOBPILOT_ADZUNA_APP_ID="…" JOBPILOT_ADZUNA_APP_KEY="…"

python -m jobpilot beta-run --user anna
```

A run: fetch from the enabled sources → dedupe → pre-filter on title (target roles + keywords + a built-in broad list) and location
(a named country DE/AT, a region of it, or a configured city), no LLM involved → LLM scoring in batches → postings
scoring at least `min_score` → top N → a tailored CV and a
cover letter per job → summary printed and written to `summary.json`.

- **Key check:** the key must be 20–200 printable characters without spaces or line breaks, and one small request
  (counted in `max_llm_calls`) must be accepted. Otherwise the run stops before fetching, with the provider's message.
- **Cost guard:** at most `max_llm_calls` per run. Scoring stops at `max_llm_calls - (top_n + 1)` so the
  documents for the top jobs always fit; unscored postings are counted in the summary.
- **Retries:** a request that fails with a rate limit, a server error or a timeout is repeated up to twice (after 2 s and
  6 s). Each attempt counts towards `max_llm_calls`. A used-up daily quota or a rejected key is not retried.
  A reply that should be JSON but is cut off or unreadable is asked for once more, with a higher token limit; the run
  log keeps its first 300 characters and the provider's finish reason.
- **Title pre-filter:** a title must contain a target role, a keyword, or a term from a built-in list that is
  intentionally broad (data, daten, python, entwickler, ki, ml, …); the LLM scoring is the real relevance filter.
  Terms of up to 3 characters match whole words only. `[search] title_terms_extra = ["controller"]` adds more terms.
- **Location pre-filter:** a posting passes if it names any of your `countries` ("Budapest, Vienna" passes for AT),
  including German and Austrian states, or one of your `cities`. Postings with no location or only "remote" /
  "homeoffice" are dropped unless `[search] keep_unknown_location = true`.
- **Minimum score:** `[output] min_score` (0–100, default 40). Only postings scored at least this get documents, up to
  `top_n`; the rest stay in the database with their score, and the summary counts them. `0` shortlists regardless of score.
- **Earlier runs:** postings scored before are not scored again; jobs that got documents are not shortlisted again.
  A shortlisted job whose documents failed competes again in the next run that finds the posting, with its old score.
- **Language:** letter and CV are written in the language of the posting (German or English), wherever the job is and
  whatever the user's German level. Set both `availability_de` and `availability` if the letters should state one.
- **CV translation:** made once per language and cached in `cache/cv.<lang>.md`. It must have the same number of
  sections as `cache/cv.md`, about as many bullet points and at least 70% of its length. Otherwise it is moved to
  `cv.<lang>.md.rejected`, jobs in that language get no documents, and the next run translates again.
- **Letter review:** each letter is checked for availability statements when none is configured for its language, for a wrong
  signature, and for numbers found neither in the CV nor in the posting
  ("1,4 Millionen", "1.4M" and "1,400,000" count as the same number). Such jobs keep their documents but are marked
  **needs review** in `shortlist.md` and counted in the summary; read those letters before sending them.
- **Invalid model output** (score not a number or out of 0–100, missing fields) skips that posting with the
  reason in the summary.

## What beta mode never does

No form filling, no submission, no browser automation, no mailbox or IMAP access, no dashboard server, no
karriere.at scraping, no free-tier model rotation, no keys read from files.
