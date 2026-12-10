"""beta-run: fetch → dedupe → pre-filter → LLM score → top N → tailored CV + cover letter, per user.

Reuses pipeline.fetch (sources + dedupe into the user's DB), match.scoring_profile / BATCH_PROMPT and
tailor.tailor / docx_bytes. Never imports apply, server, web, mailbox or replies.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

from ..core import ROOT, HttpError, connect, now_iso
from ..match import scoring_profile
from ..pipeline import ensure_description, fetch
from ..tailor import _slug, availability, base_cv, detect_lang, docx_bytes, tailor
from .checks import check_letter, translation_problem
from .errors import ApiKeyRejectedError, BetaError, CostLimitReachedError, InvalidLLMOutputError
from .filters import TITLE_REASON, country_of, drop_reason
from .llm import API_KEY_ENV, TRUNCATED, BetaLLM
from .report import (
    RunError,
    RunSummary,
    ShortlistEntry,
    format_summary,
    write_shortlist_md,
    write_summary_json,
)
from .scoring import batch_prompt, one_line, parse_batch, posting_block, tailoring_description
from .settings import BetaSettings, load_settings
from .workspace import Workspace, new_output_dir, open_workspace, prepare_cv

USERS_ROOT = ROOT / "users"
MIN_DESCRIPTION = 300  # shorter texts are completed from the job page before scoring (as the prototype does)
Echo = Callable[[str], None]


def run_user(
    user_id: str,
    users_root: Path = USERS_ROOT,
    *,
    today: date | None = None,
    env: Mapping[str, str] = os.environ,
    echo: Echo | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> RunSummary:
    """One beta run for one user. Raises a BetaError subclass for problems the operator must fix
    (bad id, missing workspace/config/CV, missing or rejected API key)."""
    ws = open_workspace(users_root, user_id)
    settings = load_settings(ws)
    llm = BetaLLM(
        settings.llm.provider,
        settings.llm.model,
        settings.llm.base_url,
        settings.llm.max_llm_calls,
        env,
        sleep,
    )
    cv_md = prepare_cv(ws, settings.user.cv_file)
    day = today or date.today()
    logger = _open_log(ws, day)
    llm.log = logger.info
    try:
        llm.preflight()
        out_dir = new_output_dir(ws, day)
        return _Run(ws, settings, llm, cv_md, out_dir, day, logger, echo, env).execute()
    finally:
        for h in list(logger.handlers):
            h.close()
            logger.removeHandler(h)


def main(user_id: str, users_root: Path | None = None) -> int:
    """The `beta-run` command: prints progress and the summary; exit status 2 on an operator error."""
    try:
        summary = run_user(user_id, users_root or USERS_ROOT, echo=print)
    except BetaError as e:
        print(f"beta-run: {e}", file=sys.stderr)
        return 2
    print()
    print(format_summary(summary))
    return 0


def _open_log(ws: Workspace, day: date) -> logging.Logger:
    logger = logging.getLogger(f"jobpilot.beta.{ws.user_id}")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.FileHandler(ws.logs / f"{day.isoformat()}.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    logger.addHandler(handler)
    return logger


def _language(row: Mapping[str, Any]) -> str:
    """The language a posting is written in, "de" or "en"."""
    return detect_lang(f"{row['title']} {row['description'] or ''}")


class _Run:
    def __init__(
        self,
        ws: Workspace,
        settings: BetaSettings,
        llm: BetaLLM,
        cv_md: Path,
        out_dir: Path,
        day: date,
        logger: logging.Logger,
        echo: Echo | None,
        env: Mapping[str, str],
    ) -> None:
        self.ws, self.settings, self.llm, self.cv_md = ws, settings, llm, cv_md
        self.out_dir, self.day, self.logger, self.echo, self.env = out_dir, day, logger, echo, env
        self.cfg: dict[str, Any] = {}
        self.unusable_cv: dict[str, str] = {}  # language → why there is no CV in it in this run
        self.summary = RunSummary(
            user_id=ws.user_id,
            date=day.isoformat(),
            model=settings.llm.model,
            started=now_iso(),
            output_dir=str(out_dir),
            llm_call_limit=settings.llm.max_llm_calls,
        )

    # ------------------------------------------------------------------ logging
    def log_only(self, msg: str) -> None:
        self.logger.info(msg.rstrip())

    def say(self, msg: str) -> None:
        self.log_only(msg)
        if self.echo:
            self.echo(msg)

    def error(self, stage: str, posting_id: str | None, reason: str) -> None:
        self.summary.errors.append(RunError(stage, posting_id, reason[:300]))
        self.say(f"  ⚠ [{stage}] {posting_id or '-'}: {reason[:300]}")

    # ------------------------------------------------------------------ steps
    def execute(self) -> RunSummary:
        s = self.summary
        self.say(f"Beta run for {self.ws.user_id} → {self.out_dir}")
        names, source_cfgs, skipped = self.settings.select_sources(self.env)
        for reason in skipped:
            self.error("sources", None, reason)
        self.cfg = self.settings.to_prototype_cfg(self.ws, self.cv_md, self.out_dir, source_cfgs)
        con = connect(self.cfg)
        try:
            rows = self._fetch(con, names)
            kept = self._prefilter(con, rows)
            self._score(con, kept)
            entries = self._shortlist(con, kept)
        finally:
            con.close()
        s.llm_calls = self.llm.budget.used
        s.token_usage = asdict(self.llm.usage)
        s.finished = now_iso()
        write_shortlist_md(entries, self.settings.user.name, s.date, self.out_dir)
        write_summary_json(s, self.out_dir)
        self.log_only(format_summary(s))
        return s

    def _fetch(self, con: sqlite3.Connection, names: list[str]) -> list[dict[str, Any]]:
        s = self.summary
        if names:
            self.say(f"Fetching from {', '.join(names)}…")
            totals = fetch(self.cfg, con, only=names, log=self.say)
        else:
            totals = {}
            self.error("sources", None, "no sources enabled in config.toml")
        for name, (fetched, new, err) in totals.items():
            s.fetched_per_source[name] = {"fetched": fetched, "new": new, "error": err}
            if err:
                self.error("fetch", None, f"{name}: {err}")
        # postings seen in this run, after dedupe (core.upsert merges the same company + title across sources)
        rows = [
            dict(r)
            for r in con.execute("SELECT * FROM jobs WHERE last_seen >= ? ORDER BY first_seen", (s.started,))
        ]
        s.unique_postings = len(rows)
        for r in rows:
            s.per_country[country_of(r["location"] or "", self.settings.countries)] += 1
        return rows

    def _prefilter(self, con: sqlite3.Connection, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        st = self.settings
        kept: list[dict[str, Any]] = []
        dropped = {"dropped_title": 0, "dropped_location": 0}
        for r in rows:
            reason = drop_reason(
                r["title"] or "",
                r["location"] or "",
                st.title_terms,
                st.countries,
                st.cities,
                st.keep_unknown_location,
            )
            if reason:
                dropped["dropped_title" if reason == TITLE_REASON else "dropped_location"] += 1
                con.execute(
                    "UPDATE jobs SET status='filtered', notes=? WHERE id=? AND status != 'shortlisted'",
                    (reason, r["id"]),
                )
                self.log_only(f"  pre-filter dropped {r['id']}: {reason}")
                continue
            if r["status"] == "filtered":
                con.execute("UPDATE jobs SET status='new', notes=NULL WHERE id=?", (r["id"],))
            kept.append(r)
        con.commit()
        self.summary.after_prefilter = len(kept)
        self.summary.prefilter = {**dropped, "kept": len(kept)}
        self.say(f"  pre-filter: kept {len(kept)} of {len(rows)} postings")
        return kept

    def _score(self, con: sqlite3.Connection, kept: list[dict[str, Any]]) -> None:
        s, llm = self.summary, self.llm
        todo = [r for r in kept if r["ai_score"] is None]
        s.reused_scores = len(kept) - len(todo)
        if not todo:
            return
        limit = max(0, self.settings.llm.max_llm_calls - self.settings.tailoring_reserve)
        if llm.budget.used >= limit:
            self._stop_scoring(len(todo), limit)
            return
        self.say(f"Scoring {len(todo)} posting(s)…")
        profile = scoring_profile(self.cfg, llm, self.say)
        size = self.settings.llm.batch_size
        for k in range(0, len(todo), size):
            if llm.budget.used >= limit:
                self._stop_scoring(len(todo) - k, limit)
                return
            chunk = [self._with_text(con, r) for r in todo[k : k + size]]
            refs = [f"j{i + 1}" for i in range(len(chunk))]
            prompt = batch_prompt(
                self.cfg, profile, [posting_block(ref, job) for ref, job in zip(refs, chunk, strict=True)]
            )
            try:
                reply = llm.json(prompt, max_tokens=450 * len(chunk))
            except CostLimitReachedError:
                self._stop_scoring(len(todo) - k, limit)
                return
            except HttpError as e:
                if e.status in (401, 403):
                    raise ApiKeyRejectedError(
                        f"the LLM provider rejected {API_KEY_ENV}; check the key: {e}"
                    ) from e
                self._batch_failed(chunk, f"LLM request failed: {e}")
                continue
            except (InvalidLLMOutputError, ValueError) as e:
                self._batch_failed(chunk, f"invalid LLM output: {e}")
                continue
            except OSError as e:
                self._batch_failed(chunk, f"LLM request failed: {e}")
                continue
            valid, reasons = parse_batch(reply, refs)
            for ref, job in zip(refs, chunk, strict=True):
                if ref not in valid:
                    self.error("score", job["id"], f"skipped, invalid LLM output: {reasons[ref]}")
                    continue
                sc = valid[ref]
                con.execute(
                    "UPDATE jobs SET ai_score=?, ai_json=?, status='scored' WHERE id=?",
                    (
                        sc.score,
                        json.dumps({**sc.raw, "model": llm.last_model}, ensure_ascii=False),
                        job["id"],
                    ),
                )
                s.scored += 1
                self.say(f"  {sc.score:3d}  {one_line(job['title'])[:60]} — {one_line(job['company'])[:30]}")
            con.commit()

    def _with_text(self, con: sqlite3.Connection, row: dict[str, Any]) -> dict[str, Any]:
        job = dict(row)
        if len(job.get("description") or "") < MIN_DESCRIPTION:
            job = ensure_description(self.cfg, con, job, log=self.log_only)
        return job

    def _batch_failed(self, chunk: list[dict[str, Any]], reason: str) -> None:
        for job in chunk:
            self.error("score", job["id"], f"skipped, {reason}")

    def _stop_scoring(self, remaining: int, limit: int) -> None:
        self.summary.cost_limit_reached = True
        self.summary.not_scored_cost_limit = remaining
        self.error(
            "score",
            None,
            f"cost guard: scoring budget of {limit} LLM call(s) used "
            f"(max_llm_calls minus {self.settings.tailoring_reserve} kept for documents); "
            f"{remaining} posting(s) not scored, continuing with the scored ones",
        )

    def _shortlist(self, con: sqlite3.Connection, kept: list[dict[str, Any]]) -> list[ShortlistEntry]:
        """Documents for the best top_n of this run's postings that have none yet. That includes jobs
        shortlisted earlier whose documents failed: their app_dir is empty."""
        ids = {r["id"] for r in kept}
        scored = [
            dict(r)
            for r in con.execute(
                "SELECT * FROM jobs WHERE ai_score IS NOT NULL "
                "AND (status != 'shortlisted' OR app_dir IS NULL) ORDER BY ai_score DESC, first_seen ASC"
            )
            if r["id"] in ids
        ]
        floor = self.settings.min_score
        self.summary.below_min_score = sum(r["ai_score"] < floor for r in scored)
        rows = [r for r in scored if r["ai_score"] >= floor][: self.settings.top_n]
        if rows:
            self.say(f"Writing documents for the top {len(rows)}…")
            self._translate_cv({_language(r) for r in rows})
        entries: list[ShortlistEntry] = []
        for rank, r in enumerate(rows, 1):
            ai = json.loads(r["ai_json"] or "{}")
            folder, err = self._tailor(rank, r, ai)
            con.execute(
                "UPDATE jobs SET status='shortlisted', app_dir=? WHERE id=?",
                (str(self.out_dir / folder) if folder else None, r["id"]),
            )
            con.commit()
            entries.append(
                ShortlistEntry(
                    rank=rank,
                    title=r["title"] or "",
                    company=r["company"] or "",
                    city=r["location"] or "",
                    country=country_of(r["location"] or "", self.settings.countries),
                    score=int(r["ai_score"]),
                    why=str(ai.get("why", "")),
                    gaps=str(ai.get("gaps", "")),
                    url=r["url"] or "",
                    source=r["source"] or "",
                    documents=folder,
                    documents_error=err,
                )
            )
        self.summary.shortlisted = len(entries)
        return entries

    def _translate_cv(self, languages: set[str]) -> None:
        """Has tailor.base_cv() make or reuse the CV in each language needed, and checks it before any letter
        does. An incomplete one is moved to cv.<lang>.md.rejected, so the next run translates again."""
        source = self.cv_md.read_text(encoding="utf-8")
        for lang in sorted(languages - {detect_lang(source)}):
            calls = self.llm.budget.used
            try:
                base_cv(self.cfg, lang, self.llm, self.say)
            except (HttpError, BetaError, ValueError, OSError) as e:
                self.summary.cost_limit_reached |= isinstance(e, CostLimitReachedError)
                self.unusable_cv[lang] = f"CV translation failed: {type(e).__name__}: {e}"
                continue
            translated = self._translation(lang)
            if translated is None:  # base_cv() does not keep a translation below 60% of the original
                problem: str | None = "it is much shorter than the original"
            elif self.llm.budget.used > calls and self.llm.finish_reason in TRUNCATED:
                problem = f"the reply was cut off (finish reason: {self.llm.finish_reason})"
            else:
                problem = translation_problem(source, translated.read_text(encoding="utf-8"))
            if problem:
                self.unusable_cv[lang] = "CV translation incomplete; re-run"
                self.say(f"  ⚠ CV translation ({lang}) rejected: {problem}")
                if translated:
                    translated.replace(translated.with_name(f"{translated.name}.rejected"))

    def _translation(self, lang: str) -> Path | None:
        """The cached translation of the CV, unless it is older than the CV (tailor.base_cv()'s rule)."""
        path = self.cv_md.with_name(f"{self.cv_md.stem}.{lang}.md")
        return path if path.is_file() and path.stat().st_mtime >= self.cv_md.stat().st_mtime else None

    def _tailor(self, rank: int, r: dict[str, Any], ai: dict[str, Any]) -> tuple[str | None, str | None]:
        """(folder name, issues to review in the letter or None), or (None, reason) if no documents were
        written. Letter and CV are in the language the posting is written in."""
        if self.llm.budget.used >= self.llm.budget.limit:
            self.summary.cost_limit_reached = True
            reason = f"cost guard: max_llm_calls ({self.llm.budget.limit}) reached"
            self.error("tailor", r["id"], reason)
            return None, reason
        lang = _language(r)  # of the original text: the description passed on below has an English note
        if reason := self.unusable_cv.get(lang):
            self.error("tailor", r["id"], reason)
            return None, reason
        name = f"{rank:02d}-{_slug(r['company'] or 'company')[:30]}-{_slug(r['title'] or 'job')[:40]}"
        folder = self.out_dir / name
        folder.mkdir()
        job = {
            **r,
            "app_dir": str(folder),
            "title": one_line(r["title"]),
            "company": one_line(r["company"]),
            "location": one_line(r["location"]),
            "ai_json": json.dumps({**ai, "language": lang}, ensure_ascii=False),
            "description": tailoring_description(f"r{rank}", r["description"]),
        }
        try:
            tailor(self.cfg, job, self.llm, log=self.say, strict=True)
            for doc, filename in (("letter", "cover_letter.docx"), ("cv", "cv_tailored.docx")):
                (folder / filename).write_bytes(docx_bytes(self.cfg, folder, doc))
        except CostLimitReachedError as e:
            self.summary.cost_limit_reached = True
            reason = str(e)
        except (HttpError, BetaError, ValueError, OSError) as e:
            # tailor() wraps whatever went wrong in a generic HTTP 503; the cause is what helps
            cause = e.__cause__ or e
            if isinstance(cause, CostLimitReachedError):
                self.summary.cost_limit_reached = True
            reason = f"tailoring failed: {type(cause).__name__}: {cause}"
        else:
            (folder / ".template").unlink(missing_ok=True)  # prototype dashboard marker, meaningless here
            self.summary.tailored += 1
            return name, self._review_letter(folder, r, lang)
        shutil.rmtree(folder)
        self.error("tailor", r["id"], reason)
        return None, reason

    def _review_letter(self, folder: Path, r: dict[str, Any], lang: str) -> str | None:
        """What check_letter finds in the letter just written, as one line; None if it is fine."""
        issues = check_letter(
            (folder / "cover_letter.txt").read_text(encoding="utf-8"),
            self._cv_texts(lang),
            "\n".join(r[k] or "" for k in ("title", "company", "location", "description")),
            self.settings.user.name,
            bool(availability(r["types"] or "", lang, self.cfg)),
        )
        if not issues:
            return None
        self.summary.letters_flagged += 1
        review = "; ".join(issues)
        self.say(f"  ⚠ [review] {r['id']}: {review}")
        return review

    def _cv_texts(self, lang: str) -> list[str]:
        """The CV and, if tailor.base_cv() made or reused one for this letter, its translation."""
        texts = [self.cv_md.read_text(encoding="utf-8")]
        if translated := self._translation(lang):
            texts.append(translated.read_text(encoding="utf-8"))
        return texts
