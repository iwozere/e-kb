"""Claude wrapper: the Claude subscription CLI first, the Anthropic API as fallback.

All AI calls use claude-sonnet-5-5. LLM_BACKEND chooses the route:
  auto (default)  ``claude -p`` (subscription, see claude_cli.py); when it
                  fails, the same request goes to the API if ANTHROPIC_API_KEY
                  is set.
  cli             subscription CLI only.
  api             Anthropic API only (the old behaviour).
After a usage-limit or login failure the CLI is skipped for CLI_COOLDOWN_S, so
every message doesn't wait for a CLI that will fail again.

The CLI has no multi-turn input: /ask history is sent as a transcript in the
prompt. ``max_tokens`` / ``cache_system`` only apply on the API route.

Prompt caching (API route):
  Pass cache_system=True to mark the system prompt as ephemeral-cacheable.
  Useful when the same system prompt is repeated across many calls (e.g. /ask,
  /draft where the user profile is static). Anthropic caches it for ~5 minutes,
  cutting input-token costs ~60-70 % on warm hits.
"""
import asyncio
import logging
import time
from typing import Literal, Union

import anthropic

from bot.services.claude_cli import CliError, run_cli
from bot.utils.config import settings

logger = logging.getLogger(__name__)

MODEL = "claude-sonnet-5-5"

Effort = Literal["low", "medium", "high"]

CLI_COOLDOWN_S = 3600.0
# The CLI is a separate process per call; don't start many at once on the Pi.
_CLI_CONCURRENCY = 2

_client: anthropic.AsyncAnthropic | None = None
_cli_semaphore: asyncio.Semaphore | None = None
_cli_blocked_until = 0.0
_cli_block_reason = ""


class LLMUsageError(Exception):
    """Raised when Claude fails for an account-level reason — subscription
    usage limit or login, out of API credits, a bad/revoked API key, or a
    rate limit — rather than a transient network hiccup or a parsing error.

    Callers that currently swallow LLM failures with a generic fallback
    (classifier.py, etc.) should let this specific error propagate so the
    user/admin can be warned with a clear, actionable message instead of a
    silent degrade or a generic "something went wrong".
    """


# BadRequestError (400) is also used for ordinary malformed-request cases,
# so only treat it as a usage error when the message says so.
_BILLING_KEYWORDS = ("credit balance", "billing", "insufficient credit")


def _usage_error_reason(exc: Exception) -> str | None:
    """Return a short human-readable reason if ``exc`` is an account/usage
    failure, else None."""
    if isinstance(exc, anthropic.AuthenticationError):
        return "invalid or revoked API key"
    if isinstance(exc, anthropic.PermissionDeniedError):
        return "API key lacks permission"
    if isinstance(exc, anthropic.RateLimitError):
        return "rate limited / quota exceeded"
    if isinstance(exc, anthropic.BadRequestError):
        message = str(exc).lower()
        if any(kw in message for kw in _BILLING_KEYWORDS):
            return "out of API credits"
    return None


_CLI_USAGE_REASONS = {
    "quota": "Claude subscription usage limit reached",
    "auth": "Claude CLI not logged in or subscription ended",
}


def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)
    return _client


def _build_system(text: str, cache: bool) -> Union[str, list]:
    if cache:
        return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]
    return text


async def _create_message(*, max_tokens: int, system, messages: list, effort: Effort):
    """Shared API call site for messages.create(). Translates account/usage-level
    API errors into LLMUsageError so callers can distinguish them from
    transient or parsing failures; other errors propagate unchanged."""
    if not settings.anthropic_api_key:
        raise LLMUsageError("no ANTHROPIC_API_KEY for the API fallback")
    try:
        return await _get_client().messages.create(
            model=MODEL,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            output_config={"effort": effort},
            # No thinking before the answer: it would count toward the small max_tokens limits.
            thinking={"type": "between_tools"},
        )
    except anthropic.APIStatusError as e:
        reason = _usage_error_reason(e)
        if reason:
            raise LLMUsageError(reason) from e
        raise


def _history_prompt(history: list[dict], user: str) -> str:
    """Flatten /ask history into one prompt for the CLI (no multi-turn input)."""
    if not history:
        return user
    lines = ["Conversation so far:"]
    for msg in history:
        speaker = "User" if msg.get("role") == "user" else "Assistant"
        lines.append(f"{speaker}: {msg.get('content', '')}")
    lines += ["", "Answer the user's new message:", user]
    return "\n".join(lines)


def _cli_blocked() -> str | None:
    return _cli_block_reason if time.monotonic() < _cli_blocked_until else None


def _block_cli(reason: str) -> None:
    global _cli_blocked_until, _cli_block_reason
    _cli_blocked_until = time.monotonic() + CLI_COOLDOWN_S
    _cli_block_reason = reason


async def _cli_text(system: str, prompt: str, effort: Effort) -> str:
    global _cli_semaphore
    if _cli_semaphore is None:
        _cli_semaphore = asyncio.Semaphore(_CLI_CONCURRENCY)
    async with _cli_semaphore:
        return await run_cli(MODEL, system, prompt, effort=effort)


async def _generate(*, system: str, messages: list, cli_prompt: str, max_tokens: int, cache_system: bool, effort: Effort) -> str:
    """CLI first (unless LLM_BACKEND=api), then the API as fallback."""
    backend = settings.llm_backend
    has_api = bool(settings.anthropic_api_key)
    if backend in ("auto", "cli"):
        blocked = _cli_blocked()
        if blocked and backend == "auto" and has_api:
            logger.info("Claude CLI skipped (%s); using the API", blocked)
        else:
            try:
                return await _cli_text(system, cli_prompt, effort)
            except CliError as e:
                if e.kind in _CLI_USAGE_REASONS:
                    _block_cli(str(e))
                if backend == "cli" or not has_api:
                    if e.kind in _CLI_USAGE_REASONS:
                        raise LLMUsageError(_CLI_USAGE_REASONS[e.kind]) from e
                    raise RuntimeError(f"Claude CLI failed: {e}") from e
                logger.warning("Claude CLI failed (%s: %s); falling back to the API", e.kind, e)
    response = await _create_message(
        max_tokens=max_tokens,
        system=_build_system(system, cache_system),
        messages=messages,
        effort=effort,
    )
    # Only text blocks carry text; the content list can also hold other block types.
    return "".join(block.text for block in response.content if isinstance(block, anthropic.types.TextBlock))


async def complete(
    system: str,
    user: str,
    max_tokens: int = 1000,
    cache_system: bool = False,
    effort: Effort = "low",
) -> str:
    """Single-turn completion with optional system-prompt caching.

    ``effort`` defaults to "low" — most callers are classification, title
    generation, /log parsing, or digest summarization, which don't need deep
    reasoning. Pass "medium"/"high" at the call site for tasks that do (e.g.
    /draft's style_engine.py).

    Raises ``LLMUsageError`` (instead of the raw SDK exception) when the
    call fails for an account-level reason — out of credits, bad API key,
    rate limit — so callers can show a distinct warning.
    """
    return await _generate(
        system=system,
        messages=[{"role": "user", "content": user}],
        cli_prompt=user,
        max_tokens=max_tokens,
        cache_system=cache_system,
        effort=effort,
    )


async def complete_with_history(
    system: str,
    history: list[dict],
    user: str,
    max_tokens: int = 2000,
    cache_system: bool = True,
    effort: Effort = "medium",
) -> str:
    """
    Multi-turn completion with conversation history.

    Put the STATIC part of your prompt in ``system`` (user profile, persona).
    Put DYNAMIC context (search results) in the ``user`` message so the system
    prompt remains identical across calls and caching stays effective.

    ``effort`` defaults to "medium" — used only by /ask, which needs more
    reasoning than the single-turn classification/parsing calls.

    Raises ``LLMUsageError`` (instead of the raw SDK exception) when the
    call fails for an account-level reason — out of credits, bad API key,
    rate limit — so callers can show a distinct warning.
    """
    messages = list(history) + [{"role": "user", "content": user}]
    return await _generate(
        system=system,
        messages=messages,
        cli_prompt=_history_prompt(history, user),
        max_tokens=max_tokens,
        cache_system=cache_system,
        effort=effort,
    )
