"""Billed, single-model LLM client for beta runs: key from JOBPILOT_BETA_API_KEY only, no model rotation,
a hard cap on calls per run and token accounting."""

from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.error import URLError

from ..core import HttpError
from ..llm import LLM
from .errors import CostLimitReachedError, InvalidLLMOutputError, MissingApiKeyError

API_KEY_ENV = "JOBPILOT_BETA_API_KEY"
RETRY_WAITS = (2, 6)  # seconds before the second and the third attempt
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_DAILY_QUOTA = re.compile(r"per[ _-]?day|daily", re.I)


@dataclass
class TokenUsage:
    input: int = 0
    output: int = 0
    total: int = 0
    calls_reporting: int = 0

    def add(self, usage: Mapping[str, object]) -> None:
        """Adds one reply's usage: OpenAI-style (prompt/completion_tokens) or Anthropic/Ollama-style
        (input/output_tokens). Replies without usage are not counted."""
        inp = _count(usage.get("prompt_tokens", usage.get("input_tokens")))
        out = _count(usage.get("completion_tokens", usage.get("output_tokens")))
        if inp is None and out is None:
            return
        self.input += inp or 0
        self.output += out or 0
        self.total += _count(usage.get("total_tokens")) or (inp or 0) + (out or 0)
        self.calls_reporting += 1


def _count(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


class CallBudget:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.used = 0

    def spend(self) -> None:
        if self.used >= self.limit:
            raise CostLimitReachedError(f"reached max_llm_calls ({self.limit}) for this run")
        self.used += 1


class BetaLLM(LLM):
    """Reuses LLM._call (the HTTP request for each provider); everything around it is replaced."""

    def __init__(
        self,
        provider: str,
        model: str,
        base_url: str,
        max_calls: int,
        env: Mapping[str, str] = os.environ,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        key = env.get(API_KEY_ENV, "").strip()
        if not key:
            raise MissingApiKeyError(
                f"{API_KEY_ENV} is not set. Beta runs use a billed API key from that environment variable "
                f"only: export {API_KEY_ENV}=... (never put it in a file in the repo)"
            )
        self.provider = provider
        self.model = model
        self.models = [model]
        self.base = base_url.rstrip("/")
        self.key = key
        self.last_model = ""
        self.last_usage: dict[str, object] = {}
        self.budget = CallBudget(max_calls)
        self.usage = TokenUsage()
        self.sleep = sleep
        self.last_error: Exception | None = None

    def chat(
        self, prompt: str, *, json_mode: bool = False, max_tokens: int = 1500, best: bool = False
    ) -> str:
        """Asks the configured model, up to three times if the provider is overloaded or unreachable.

        `best` is accepted for compatibility; there is only one model."""
        for wait in RETRY_WAITS:
            try:
                return self._attempt(prompt, json_mode, max_tokens)
            except (HttpError, OSError) as e:
                if not _is_transient(e):
                    raise
            self.sleep(wait)
        return self._attempt(prompt, json_mode, max_tokens)

    def _attempt(self, prompt: str, json_mode: bool, max_tokens: int) -> str:
        """One request, counted against the budget. Its error, if any, is kept in last_error."""
        self.budget.spend()
        self.last_usage = {}
        try:
            out = self._call(self.model, prompt, json_mode, max_tokens)
        except Exception as e:
            self.last_error = e
            raise
        self.usage.add(self.last_usage)
        self.last_model = self.model
        if not out.strip():
            raise InvalidLLMOutputError("the model returned an empty reply")
        return out


def _is_transient(e: Exception) -> bool:
    """Worth another attempt: overload, rate limit or network trouble, but not a used-up daily quota."""
    if isinstance(e, HttpError):
        return e.status in RETRY_STATUSES and not (e.status == 429 and _DAILY_QUOTA.search(e.body))
    return isinstance(e, (TimeoutError, URLError, ConnectionError))
