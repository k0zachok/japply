"""Errors of the beta runner. Workspace, config and key errors stop a run; cost-limit and
invalid-output errors are caught by the runner and recorded in the summary."""

from __future__ import annotations


class BetaError(Exception):
    """Base class: the CLI prints the message and exits with status 2."""


class InvalidUserIdError(BetaError):
    """The user id is not [a-z0-9_-]+ (blocks path traversal)."""


class WorkspaceError(BetaError):
    """The user's workspace is missing, incomplete or points outside users/."""


class BetaConfigError(BetaError):
    """The user's config.toml is invalid."""


class MissingApiKeyError(BetaError):
    """JOBPILOT_BETA_API_KEY is not set."""


class ApiKeyRejectedError(BetaError):
    """The LLM provider refused the key (HTTP 401/403)."""


class CostLimitReachedError(BetaError):
    """The run has made as many LLM calls as max_llm_calls allows."""


class InvalidLLMOutputError(BetaError):
    """The model's reply is missing fields or has values out of range."""
