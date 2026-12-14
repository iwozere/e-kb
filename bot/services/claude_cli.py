"""Claude Code CLI (``claude -p``) as an async LLM backend, billed to the Claude
subscription the CLI is logged in with (same approach as _ideas' cli_runner.py).

- ``--output-format json`` prints one envelope with ``result`` (the text),
  ``is_error``, ``subtype``, ``api_error_status``, ``usage``, ``total_cost_usd``.
- On errors the CLI exits 1, prints ``[claude-code:<code>] {...}`` on stderr
  and usually still an envelope on stdout.
- Tools, MCP servers, settings and session storage are switched off, and
  ANTHROPIC_API_KEY is removed from the CLI's environment so it can never bill
  the API instead of the subscription.

The CLI must be installed and logged in (``claude`` then ``/login``) as the
user the bot runs as. ``CLAUDE_CLI_BIN`` overrides where it is looked up.
"""
import asyncio
import json
import logging
import os
import re
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 180.0
DEFAULT_CWD = Path.home() / ".cache" / "e-kb" / "claude-cli"

_QUOTA = re.compile(
    r"usage limit|rate[ _-]?limit|limit (?:reached|exceeded)|(?:5-hour|five-hour|weekly|daily) limit"
    r"|limit will reset|resets? at|too many requests|quota",
    re.IGNORECASE,
)
_AUTH = re.compile(
    r"not logged in|/login|log ?in again|authenticat|unauthori[sz]ed|oauth|credential|subscription|invalid api key",
    re.IGNORECASE,
)
_STDERR_CODE = re.compile(r"\[claude-code:([a-z0-9_]+)\]")
_STRIPPED_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")


class CliError(Exception):
    """A failed CLI call. ``kind`` is "quota", "auth" (not logged in,
    subscription ended, binary missing), "timeout" or "other"."""

    def __init__(self, message: str, kind: str = "other") -> None:
        super().__init__(message)
        self.kind = kind


def find_binary() -> str:
    """CLAUDE_CLI_BIN, else PATH, else ~/.local/bin/claude (systemd services
    usually don't have ~/.local/bin on their PATH)."""
    configured = os.environ.get("CLAUDE_CLI_BIN", "").strip()
    if configured:
        return configured
    found = shutil.which("claude")
    if found:
        return found
    local = Path.home() / ".local" / "bin" / "claude"
    return str(local) if local.exists() else "claude"


def parse_envelope(stdout: str) -> dict | None:
    """The JSON envelope, tolerating log lines before it."""
    text = stdout.strip()
    if not text:
        return None
    try:
        value = json.loads(text)
    except ValueError:
        value = None
        for line in reversed(text.splitlines()):
            if line.lstrip().startswith("{"):
                try:
                    value = json.loads(line)
                    break
                except ValueError:
                    continue
    return value if isinstance(value, dict) else None


def classify_error(envelope: dict | None, stderr: str) -> str:
    """Return "quota", "auth" or "other" for a failed call."""
    status = (envelope or {}).get("api_error_status")
    if status == 429:
        return "quota"
    texts = [stderr] + [str((envelope or {}).get(k) or "") for k in ("result", "subtype", "terminal_reason", "errors")]
    if any(_QUOTA.search(t) for t in texts):
        return "quota"
    if status in (401, 403) or any(_AUTH.search(t) for t in texts):
        return "auth"
    return "other"


def build_command(binary: str, model: str, system: str, effort: str) -> list[str]:
    """The command line; the prompt goes in on stdin."""
    return [
        binary, "-p",
        "--model", model,
        "--effort", effort,
        "--output-format", "json",
        "--tools", "",
        "--restricted",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--max-turns", "2",
        "--system-prompt", system,
    ]


def cli_env() -> dict[str, str]:
    """This process's environment without API keys, with auto-update off."""
    env = {k: v for k, v in os.environ.items() if k not in _STRIPPED_ENV}
    env["DISABLE_AUTOUPDATER"] = "1"
    return env


async def run_cli(
    model: str,
    system: str,
    prompt: str,
    *,
    effort: str = "low",
    binary: str | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    cwd: Path = DEFAULT_CWD,
) -> str:
    """Make one call and return the answer text.

    Raises ``CliError`` on any failure.
    """
    binary = binary or find_binary()
    cwd.mkdir(parents=True, exist_ok=True)
    try:
        proc = await asyncio.create_subprocess_exec(
            *build_command(binary, model, system, effort),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd),
            env=cli_env(),
        )
    except FileNotFoundError as e:
        raise CliError(f"claude CLI not found at {binary}", kind="auth") from e
    try:
        out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout=timeout_s)
    except asyncio.TimeoutError as e:
        proc.kill()
        await proc.wait()
        raise CliError(f"claude didn't answer within {timeout_s:.0f} s", kind="timeout") from e

    stdout = out.decode("utf-8", errors="replace")
    stderr = err.decode("utf-8", errors="replace")
    envelope = parse_envelope(stdout)
    failed = (
        proc.returncode != 0
        or envelope is None
        or envelope.get("is_error") is True
        or envelope.get("subtype", "success") != "success"
    )
    if failed:
        match = _STDERR_CODE.search(stderr)
        code = match.group(1) if match else (envelope or {}).get("subtype")
        detail = (envelope or {}).get("result") or stderr.strip() or f"exit {proc.returncode}"
        logger.warning(
            "claude failed (exit %s, code %s, api status %s): %s | envelope: %s",
            proc.returncode, code, (envelope or {}).get("api_error_status"), stderr.strip()[:500], envelope,
        )
        raise CliError(f"claude failed ({code or 'unknown'}): {str(detail)[:300]}", kind=classify_error(envelope, stderr))

    assert envelope is not None
    usage = envelope.get("usage") or {}
    logger.info(
        "Claude CLI %s answered in %.1f s (out tokens %s, API-equivalent $%s)",
        model, (envelope.get("duration_ms") or 0) / 1000, usage.get("output_tokens"), envelope.get("total_cost_usd"),
    )
    return str(envelope.get("result") or "")
