"""Run summary and shortlist: the data, shortlist.md, summary.json and the text printed
at the end of a run."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .scoring import one_line


@dataclass(frozen=True)
class RunError:
    stage: str  # sources | fetch | prefilter | score | tailor
    posting_id: str | None
    reason: str


@dataclass(frozen=True)
class ShortlistEntry:
    rank: int
    title: str
    company: str
    city: str
    country: str
    score: int
    why: str
    gaps: str
    url: str
    source: str
    documents: str | None  # folder name inside the output folder, None if none were written
    documents_error: str | None = None  # why none were written, or what to review in the letter


@dataclass
class RunSummary:
    user_id: str
    date: str
    model: str
    started: str
    output_dir: str
    llm_call_limit: int
    finished: str = ""
    fetched_per_source: dict[str, dict[str, object]] = field(default_factory=dict)
    unique_postings: int = 0
    per_country: dict[str, int] = field(default_factory=lambda: {"DE": 0, "AT": 0, "other": 0, "unknown": 0})
    after_prefilter: int = 0
    prefilter: dict[str, int] = field(
        default_factory=lambda: {"dropped_title": 0, "dropped_location": 0, "kept": 0}
    )
    scored: int = 0
    reused_scores: int = 0
    not_scored_cost_limit: int = 0
    below_min_score: int = 0
    shortlisted: int = 0
    tailored: int = 0
    letters_flagged: int = 0
    llm_calls: int = 0
    cost_limit_reached: bool = False
    token_usage: dict[str, int] = field(default_factory=dict)
    errors: list[RunError] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def write_summary_json(summary: RunSummary, out_dir: Path) -> Path:
    path = out_dir / "summary.json"
    path.write_text(json.dumps(summary.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_shortlist_md(entries: list[ShortlistEntry], name: str, day: str, out_dir: Path) -> Path:
    lines = [
        f"# Job shortlist for {one_line(name)} — {day}",
        "",
        f"{len(entries)} job(s), best fit first. Score = estimated chance of an interview (0–100).",  # noqa: RUF001
        "",
    ]
    for e in entries:
        docs = (
            f"`{e.documents}/` (cover_letter.docx, cv_tailored.docx)"
            if e.documents
            else f"not generated ({e.documents_error})"
        )
        if e.documents and e.documents_error:
            docs += f" — **needs review:** {one_line(e.documents_error)}"
        lines += [
            f"## {e.rank}. {one_line(e.title)} — {one_line(e.company) or 'company not stated'}",
            "",
            f"- **Rank:** {e.rank}",
            f"- **City:** {one_line(e.city) or 'not stated'}",
            f"- **Country:** {e.country}",
            f"- **Score:** {e.score}",
            f"- **Why:** {one_line(e.why)}",
            f"- **Gaps:** {one_line(e.gaps) or 'none named'}",
            f"- **Apply:** {one_line(e.url)}",
            f"- **Source:** {e.source}",
            f"- **Documents:** {docs}",
            "",
        ]
    if not entries:
        lines.append("No new matching jobs in this run.")
    path = out_dir / "shortlist.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def format_summary(s: RunSummary) -> str:
    src = (
        ", ".join(
            f"{k} {v['fetched']}" + (" (error)" if v.get("error") else "")
            for k, v in s.fetched_per_source.items()
        )
        or "none"
    )
    countries = ", ".join(f"{k} {v}" for k, v in s.per_country.items())
    tok = s.token_usage
    pf = s.prefilter
    tokens = (
        f"{tok.get('input', 0)} in / {tok.get('output', 0)} out / {tok.get('total', 0)} total"
        if tok.get("calls_reporting")
        else "not reported by the API"
    )
    lines = [
        f"Beta run for {s.user_id} — {s.date} (model {s.model})",
        f"  fetched per source:  {src}",
        f"  unique postings:     {s.unique_postings}  ({countries})",
        f"  pre-filter:          dropped {pf['dropped_title']} by title, "
        f"{pf['dropped_location']} by location, kept {pf['kept']}",
        f"  scored:              {s.scored} new, {s.reused_scores} from earlier runs"
        + (f", {s.not_scored_cost_limit} not scored (cost limit)" if s.not_scored_cost_limit else ""),
        f"  shortlisted:         {s.shortlisted}, tailored {s.tailored}"
        + (f" ({s.letters_flagged} need review)" if s.letters_flagged else "")
        + (f"; {s.below_min_score} scored below min_score" if s.below_min_score else ""),
        f"  LLM calls:           {s.llm_calls} of {s.llm_call_limit}"
        + (" — limit reached" if s.cost_limit_reached else ""),
        f"  tokens:              {tokens}",
        f"  errors:              {len(s.errors)}",
    ]
    lines += [f"    - [{e.stage}] {e.posting_id or '-'}: {e.reason}" for e in s.errors[:20]]
    if len(s.errors) > 20:
        lines.append(f"    … {len(s.errors) - 20} more in summary.json")
    lines.append(f"  output:              {s.output_dir}")
    return "\n".join(lines)
