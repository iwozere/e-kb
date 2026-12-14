"""Tests for the Claude CLI backend and the CLI → API fallback.

Run: .venv/bin/python -m unittest discover -s tests
No .env or config.yaml needed: bot.utils.config is replaced by a stub.
"""
import asyncio
import json
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_settings = SimpleNamespace(anthropic_api_key="sk-test", llm_backend="auto")
_config_stub = types.ModuleType("bot.utils.config")
_config_stub.settings = _settings  # type: ignore[attr-defined]
sys.modules["bot.utils.config"] = _config_stub

from bot.services import claude_cli, llm  # noqa: E402
from bot.services.claude_cli import CliError  # noqa: E402


def _envelope(**overrides) -> str:
    env = {"type": "result", "subtype": "success", "is_error": False, "result": "hi", "usage": {"output_tokens": 3}}
    env.update(overrides)
    return json.dumps(env)


class FakeProc:
    def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0, hang: bool = False) -> None:
        self._out = stdout.encode()
        self._err = stderr.encode()
        self.returncode = returncode
        self.hang = hang
        self.killed = False
        self.stdin_data = b""

    async def communicate(self, data: bytes):
        self.stdin_data = data
        if self.hang:
            await asyncio.sleep(10)
        return self._out, self._err

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        return self.returncode


def _run(coro):
    return asyncio.run(coro)


class RunCliTests(unittest.TestCase):
    def _call(self, proc: FakeProc, timeout_s: float = 5.0):
        calls = {}

        async def fake_exec(*cmd, **kwargs):
            calls["cmd"] = cmd
            calls["env"] = kwargs["env"]
            return proc

        with mock.patch.object(claude_cli.asyncio, "create_subprocess_exec", fake_exec), \
                mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-secret"}):
            result = _run(claude_cli.run_cli("claude-sonnet-5-5", "sys", "question", binary="claude",
                                             timeout_s=timeout_s, cwd=Path(self.tmp.name)))
        return result, calls

    def setUp(self) -> None:
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_success_returns_text_and_strips_api_key(self) -> None:
        proc = FakeProc(stdout=_envelope(result="answer"))
        result, calls = self._call(proc)
        self.assertEqual(result, "answer")
        self.assertEqual(proc.stdin_data, b"question")
        self.assertNotIn("ANTHROPIC_API_KEY", calls["env"])
        self.assertEqual(calls["env"]["DISABLE_AUTOUPDATER"], "1")
        cmd = list(calls["cmd"])
        self.assertEqual(cmd[cmd.index("--model") + 1], "claude-sonnet-5-5")
        self.assertEqual(cmd[cmd.index("--effort") + 1], "low")
        self.assertEqual(cmd[cmd.index("--system-prompt") + 1], "sys")

    def test_quota_error(self) -> None:
        proc = FakeProc(stdout=_envelope(is_error=True, api_error_status=429, result="x"), returncode=1)
        with self.assertRaises(CliError) as ctx:
            self._call(proc)
        self.assertEqual(ctx.exception.kind, "quota")

    def test_auth_error(self) -> None:
        proc = FakeProc(stderr="Not logged in · Please run /login", returncode=1)
        with self.assertRaises(CliError) as ctx:
            self._call(proc)
        self.assertEqual(ctx.exception.kind, "auth")

    def test_other_error(self) -> None:
        proc = FakeProc(stdout=_envelope(is_error=True, result="model not found"),
                        stderr="[claude-code:unrecognized_model] {}", returncode=1)
        with self.assertRaises(CliError) as ctx:
            self._call(proc)
        self.assertEqual(ctx.exception.kind, "other")

    def test_timeout_kills_process(self) -> None:
        proc = FakeProc(hang=True)
        with self.assertRaises(CliError) as ctx:
            self._call(proc, timeout_s=0.05)
        self.assertEqual(ctx.exception.kind, "timeout")
        self.assertTrue(proc.killed)


def _api_response(text: str = "from api"):
    from anthropic.types import TextBlock, ThinkingBlock

    thinking = ThinkingBlock(type="thinking", thinking="...", signature="sig")
    return SimpleNamespace(content=[thinking, TextBlock(type="text", text=text)])


class FallbackTests(unittest.TestCase):
    def setUp(self) -> None:
        _settings.anthropic_api_key = "sk-test"
        _settings.llm_backend = "auto"
        llm._cli_blocked_until = 0.0
        self.api = mock.AsyncMock(return_value=_api_response())
        patcher = mock.patch.object(llm, "_create_message", self.api)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _cli(self, *effects):
        return mock.patch.object(llm, "run_cli", mock.AsyncMock(side_effect=list(effects)))

    def test_cli_answer_skips_api(self) -> None:
        with self._cli("from cli"):
            self.assertEqual(_run(llm.complete("s", "u")), "from cli")
        self.api.assert_not_called()

    def test_cli_error_falls_back_to_api(self) -> None:
        with self._cli(CliError("slow", kind="timeout"), "from cli"):
            self.assertEqual(_run(llm.complete("s", "u")), "from api")
            # a timeout doesn't block the CLI for the next call
            self.assertEqual(_run(llm.complete("s", "u")), "from cli")

    def test_quota_blocks_cli_for_later_calls(self) -> None:
        with self._cli(CliError("limit", kind="quota")) as cli:
            _run(llm.complete("s", "u"))
            _run(llm.complete("s", "u"))
        self.assertEqual(cli.call_count, 1)
        self.assertEqual(self.api.call_count, 2)

    def test_quota_without_api_key_is_usage_error(self) -> None:
        _settings.anthropic_api_key = ""
        with self._cli(CliError("limit", kind="quota")):
            with self.assertRaises(llm.LLMUsageError):
                _run(llm.complete("s", "u"))
        self.api.assert_not_called()

    def test_cli_only_backend_does_not_fall_back(self) -> None:
        _settings.llm_backend = "cli"
        with self._cli(CliError("boom")):
            with self.assertRaises(RuntimeError):
                _run(llm.complete("s", "u"))
        self.api.assert_not_called()

    def test_api_backend_skips_cli(self) -> None:
        _settings.llm_backend = "api"
        with self._cli("from cli") as cli:
            self.assertEqual(_run(llm.complete("s", "u")), "from api")
        cli.assert_not_called()

    def test_history_is_flattened_for_cli(self) -> None:
        history = [{"role": "user", "content": "q1"}, {"role": "assistant", "content": "a1"}]
        with self._cli("from cli") as cli:
            _run(llm.complete_with_history("s", history, "q2"))
        prompt = cli.call_args.args[2]
        self.assertIn("User: q1", prompt)
        self.assertIn("Assistant: a1", prompt)
        self.assertTrue(prompt.endswith("q2"))
        self.assertEqual(cli.call_args.kwargs["effort"], "medium")


class ApiRequestTests(unittest.TestCase):
    def test_request_settings(self) -> None:
        _settings.anthropic_api_key = "sk-test"
        _settings.llm_backend = "api"
        create = mock.AsyncMock(return_value=_api_response())
        client = SimpleNamespace(messages=SimpleNamespace(create=create))
        with mock.patch.object(llm, "_get_client", return_value=client):
            self.assertEqual(_run(llm.complete("s", "u")), "from api")
        request = create.call_args.kwargs
        self.assertEqual(request["model"], "claude-sonnet-5-5")
        self.assertEqual(request["output_config"], {"effort": "low"})
        self.assertEqual(request["thinking"], {"type": "between_tools"})


if __name__ == "__main__":
    unittest.main()
