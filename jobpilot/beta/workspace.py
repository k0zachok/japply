"""A user's workspace: users/<user_id>/ holds config.toml, the CV, the SQLite DB, caches, logs and output/.

Nothing is shared between users; every path the runner writes is derived from the workspace root.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .errors import InvalidUserIdError, WorkspaceError

USER_ID_RE = re.compile(r"[a-z0-9_-]{1,64}")
CV_SUFFIXES = (".pdf", ".docx")


@dataclass(frozen=True)
class Workspace:
    user_id: str
    root: Path

    @property
    def config(self) -> Path:
        return self.root / "config.toml"

    @property
    def db(self) -> Path:
        return self.root / "jobpilot.db"

    @property
    def cache(self) -> Path:
        return self.root / "cache"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def output(self) -> Path:
        return self.root / "output"

    def inside(self, rel: str) -> Path:
        """A path given in the user's config, which must stay inside the workspace."""
        p = (self.root / rel).resolve()
        if not p.is_relative_to(self.root):
            raise WorkspaceError(f"'{rel}' points outside the workspace {self.root}")
        return p


def validate_user_id(user_id: str) -> str:
    if not USER_ID_RE.fullmatch(user_id):
        raise InvalidUserIdError(
            f"invalid user id {user_id!r}: use 1-64 characters from a-z, 0-9, '_' and '-'"
        )
    return user_id


def open_workspace(users_root: Path, user_id: str) -> Workspace:
    validate_user_id(user_id)
    base = users_root.resolve()
    folder = users_root / user_id
    if not folder.is_dir():
        raise WorkspaceError(f"no workspace for '{user_id}': create {folder}/ with config.toml and the CV")
    root = folder.resolve()
    if root.parent != base:
        raise WorkspaceError(f"workspace {folder} resolves to {root}, outside {base}")
    ws = Workspace(user_id, root)
    if not ws.config.is_file():
        raise WorkspaceError(f"missing {ws.config} (start from users/config.example.toml)")
    for d in (ws.cache, ws.logs, ws.output):
        d.mkdir(exist_ok=True)
    return ws


def new_output_dir(ws: Workspace, day: date) -> Path:
    """output/<YYYY-MM-DD>/; a second run on the same day gets <date>-2, -3, …
    so sent results stay untouched."""
    base = ws.output / day.isoformat()
    candidate, n = base, 1
    while candidate.exists():
        n += 1
        candidate = ws.output / f"{day.isoformat()}-{n}"
    candidate.mkdir(parents=True)
    return candidate


def prepare_cv(ws: Workspace, cv_file: str) -> Path:
    """The CV (PDF or DOCX) as Markdown text in cache/cv.md, re-extracted only when the CV file is newer."""
    src = ws.inside(cv_file)
    if src.suffix.lower() not in CV_SUFFIXES:
        raise WorkspaceError(f"CV must be a .pdf or .docx file, got '{cv_file}'")
    if not src.is_file():
        raise WorkspaceError(f"CV file not found: {src}")
    out = ws.cache / "cv.md"
    if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    text = _pdf_text(src) if src.suffix.lower() == ".pdf" else _docx_text(src)
    if len(text.split()) < 30:
        raise WorkspaceError(
            f"could not read enough text from {src.name} (scanned image? export it as text PDF)"
        )
    out.write_text(text, encoding="utf-8")
    return out


def _pdf_text(src: Path) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        return "\n".join(page.extract_text() or "" for page in PdfReader(str(src)).pages).strip()
    except (PdfReadError, OSError, ValueError) as e:
        raise WorkspaceError(f"cannot read {src.name}: {e}") from e


def _docx_text(src: Path) -> str:
    """Headings become Markdown headings (so the tailored CV keeps its sections),
    list items become bullets."""
    from docx import Document
    from docx.opc.exceptions import PackageNotFoundError

    try:
        doc = Document(str(src))
    except (PackageNotFoundError, zipfile.BadZipFile, KeyError, OSError) as e:
        raise WorkspaceError(f"cannot read {src.name}: {e}") from e
    lines: list[str] = []
    for para in doc.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style = para.style.name if para.style is not None else ""
        if style in ("Title", "Heading 1"):
            lines.append(f"# {text}")
        elif style.startswith("Heading"):
            lines.append(f"\n## {text}")
        elif "List" in style:
            lines.append(f"- {text}")
        else:
            lines.append(text)
    for table in doc.tables:  # many CV templates lay out sections in tables
        for row in table.rows:
            cells = list(dict.fromkeys(c.text.strip() for c in row.cells if c.text.strip()))
            if cells:
                lines.append(" | ".join(cells))
    return "\n".join(lines).strip() + "\n"
