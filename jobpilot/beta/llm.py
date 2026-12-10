"""Billed, single-model LLM client for beta runs: key from JOBPILOT_BETA_API_KEY only, no model rotation,
a hard cap on calls per run and token accounting."""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from urllib.error import URLError

from ..core import HttpError, get_json
from ..llm import LLM
from .errors import (
    ApiKeyRejectedError,
    BetaConfigError,
    CostLimitReachedError,
    InvalidLLMOutputError,
    MissingApiKeyError,
)

API_KEY_ENV = "JOBPILOT_BETA_API_KEY"
KEY_LENGTH = range(20, 201)
PREFLIGHT_PROMPT = "Reply with OK."
PREFLIGHT_TOKENS = 16
REJECTED_STATUSES = frozenset({400, 401, 403})  # Gemini answers 400 to an invalid key
RETRY_WAITS = (2, 6)  # seconds before the second and the third attempt
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
THINKING_HEADROOM = 4000  # OpenAI-compatible "thinking" models spend max_tokens before they answer
JSON_RETRY_TOKENS = 4000  # more room for the second try: the same cap would cut the reply off again
TRUNCATED = frozenset({"length", "max_tokens"})  # finish reasons (OpenAI, Anthropic) of a cut-off reply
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
    """LLM's interface for one model: every attempt is counted, and the finish reason of a reply is kept."""

    def __init__(
        self,
        provider: str,
        model: str,
        base_url: str,
        max_calls: int,
        env: Mapping[str, str] = os.environ,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        key = _checked_key(env.get(API_KEY_ENV, ""))
        self.provider = provider
        self.model = model
        self.models = [model]
        self.base = base_url.rstrip("/")
        self.key = key
        self.last_model = ""
        self.last_usage: dict[str, object] = {}
        self.finish_reason = ""  # why the last reply ended, as the provider reports it
        self.budget = CallBudget(max_calls)
        self.usage = TokenUsage()
        self.sleep = sleep
        self.last_error: Exception | None = None
        self.log: Callable[[str], None] = lambda _: None  # the runner sends this to the user's run log

    def preflight(self) -> None:
        """One small request that shows whether the provider accepts the key. Other failures do not stop the
        run: later requests have their own retries and error reports."""
        try:
            self._attempt(PREFLIGHT_PROMPT, False, PREFLIGHT_TOKENS)
        except InvalidLLMOutputError:
            pass  # an empty reply: the key works, the model spent the few tokens on thinking
        except HttpError as e:
            if e.status in REJECTED_STATUSES:
                raise ApiKeyRejectedError(
                    f"the LLM provider refused the test request, nothing was fetched: {e}. "
                    f"Check {API_KEY_ENV}, and base_url and model under [llm] in config.toml"
                ) from e
            self.log(f"  key check inconclusive: {e}")
        except (OSError, ValueError) as e:
            self.log(f"  key check inconclusive: {type(e).__name__}: {e}")

    def chat(
        self, prompt: str, *, json_mode: bool = False, max_tokens: int = 1500, best: bool = False
    ) -> str:
        """Asks the configured model, up to three times if the provider is overloaded or unreachable.

        `best` is accepted for compatibility; there is only one model."""
        cap = max_tokens + (THINKING_HEADROOM if self.provider == "openai" else 0)
        for wait in RETRY_WAITS:
            try:
                return self._attempt(prompt, json_mode, cap)
            except (HttpError, OSError) as e:
                if not _is_transient(e):
                    raise
            self.sleep(wait)
        return self._attempt(prompt, json_mode, cap)

    def json(self, prompt: str, *, best: bool = False, max_tokens: int = 600) -> dict[str, object]:
        """The model's reply as a JSON object. A cut-off, empty or unparseable reply is logged and asked for
        once more, with more room; the error raised after that does not quote the reply."""
        problem = ""
        for extra in (0, JSON_RETRY_TOKENS):
            reply = ""
            try:
                reply = self.chat(prompt, json_mode=True, max_tokens=max_tokens + extra, best=best)
                return self._parse_json(reply)
            except InvalidLLMOutputError as e:
                problem = f"{e} (finish reason: {self.finish_reason or 'not reported'})"
                self.log(f"  unusable JSON reply: {problem}: {reply[:300]!r}")
        raise InvalidLLMOutputError(f"{problem}, also after a second try")

    def _parse_json(self, reply: str) -> dict[str, object]:
        if not (found := re.search(r"\{.*\}", reply, re.S)):
            raise InvalidLLMOutputError("no JSON object in the reply")
        if self.finish_reason in TRUNCATED:
            raise InvalidLLMOutputError("the reply was cut off")
        try:
            return json.loads(found[0])
        except ValueError as e:
            raise InvalidLLMOutputError(f"invalid JSON in the reply: {e}") from e

    def _call(self, model: str, prompt: str, json_mode: bool, max_tokens: int) -> str:
        """Mirrors LLM._call's request shape and must be kept in sync with it; keeps the finish reason."""
        messages = [{"role": "user", "content": prompt}]
        body: dict[str, object] = {"model": model, "messages": messages, "max_tokens": max_tokens}
        if self.provider == "anthropic":
            headers = {"x-api-key": self.key, "anthropic-version": "2023-06-01"}
            d = get_json(f"{self.base}/v1/messages", data=body, timeout=180, retries=0, headers=headers)
            self.finish_reason = d.get("stop_reason") or ""
            text = "".join(block.get("text", "") for block in d.get("content", []))
        else:
            body["temperature"] = 0.3
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            headers = {"Authorization": f"Bearer {self.key}"}
            d = get_json(f"{self.base}/chat/completions", data=body, timeout=90, retries=0, headers=headers)
            choice = (d.get("choices") or [{}])[0]
            self.finish_reason = choice.get("finish_reason") or ""
            text = (choice.get("message") or {}).get("content") or ""
        self.last_usage = d.get("usage") or {}
        return text

    def _attempt(self, prompt: str, json_mode: bool, max_tokens: int) -> str:
        """One request, counted against the budget. Its error, if any, is kept in last_error; an HttpError's
        message then includes what the provider said."""
        self.budget.spend()
        self.last_usage = {}
        self.finish_reason = ""
        try:
            out = self._call(self.model, prompt, json_mode, max_tokens)
        except Exception as e:
            self.last_error = e
            if isinstance(e, HttpError) and (said := _provider_message(e.body).replace(self.key, "[key]")):
                e.args = (f"HTTP {e.status} for {e.url}: {said[:200]}",)
            raise
        self.usage.add(self.last_usage)
        self.last_model = self.model
        if not out.strip():
            raise InvalidLLMOutputError("the model returned an empty reply")
        return out


def _checked_key(key: str) -> str:
    """The key, if it can be one at all; the error says what is wrong without showing it."""
    how = (
        f"Beta runs use a billed API key from that environment variable only: export {API_KEY_ENV}=... "
        "(never put it in a file in the repo)"
    )
    if not key:
        raise MissingApiKeyError(f"{API_KEY_ENV} is not set. {how}")
    if not all("!" <= c <= "~" for c in key):
        raise BetaConfigError(
            f"{API_KEY_ENV} contains whitespace, line breaks or characters that are not plain ASCII; "
            f"copy the key again. {how}"
        )
    if len(key) not in KEY_LENGTH:
        raise BetaConfigError(
            f"{API_KEY_ENV} has {len(key)} characters, expected {KEY_LENGTH[0]} to {KEY_LENGTH[-1]}; "
            f"copy the key again. {how}"
        )
    return key


def _provider_message(body: str) -> str:
    """The error.message field of an error reply (Gemini wraps the object in a list), else the whole reply."""
    try:
        data = json.loads(body)
        message = (data[0] if isinstance(data, list) else data)["error"]["message"]
    except (ValueError, LookupError, TypeError):
        message = body
    return " ".join(str(message).split())


def _is_transient(e: Exception) -> bool:
    """Worth another attempt: overload, rate limit or network trouble, but not a used-up daily quota."""
    if isinstance(e, HttpError):
        return e.status in RETRY_STATUSES and not (e.status == 429 and _DAILY_QUOTA.search(e.body))
    return isinstance(e, (TimeoutError, URLError, ConnectionError))
