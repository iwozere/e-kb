"""Tests for reading Claude's JSON and for sending free text through Telegram.

Run: .venv/bin/python -m unittest discover -s tests
"""
import sys
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.utils.llm_json import parse_json_object
from bot.utils.telegram_text import _length, html_parts, replace_with_text, split_text


class ParseJsonObjectTests(unittest.TestCase):
    def test_accepts_bare_fenced_and_surrounded_json(self) -> None:
        for answer in ('{"type": "note"}', '```json\n{"type": "note"}\n```', 'For {this} note: {"type": "note"} Done.'):
            with self.subTest(answer=answer):
                self.assertEqual(parse_json_object(answer), {"type": "note"})

    def test_rejects_answers_without_an_object(self) -> None:
        for answer in ("", "sport", "[1, 2]", '{"type": "no'):
            with self.subTest(answer=answer), self.assertRaises(ValueError):
                parse_json_object(answer)


class TelegramTextTests(unittest.IsolatedAsyncioTestCase):
    def test_split_keeps_all_words_within_the_limit(self) -> None:
        text = "\n".join(f"line {i} with some words" for i in range(50))
        parts = split_text(text, 100)
        self.assertTrue(all(len(part) <= 100 for part in parts))
        self.assertEqual(" ".join(parts).split(), text.split())

    def test_split_without_spaces_and_with_emoji(self) -> None:
        for text in ("x" * 250, "🏃" * 250):
            parts = split_text(text, 100)
            self.assertTrue(all(_length(part) <= 100 for part in parts))
            self.assertEqual("".join(parts), text)

    def test_parts_escape_text_but_not_the_header(self) -> None:
        self.assertEqual(html_parts("a < b & c", "<b>H</b>\n"), ["<b>H</b>\na &lt; b &amp; c"])

    async def test_long_text_edits_then_sends_with_buttons_last(self) -> None:
        message = mock.Mock(edit_text=mock.AsyncMock(), answer=mock.AsyncMock())
        markup = cast(Any, object())
        await replace_with_text(message, "word " * 2000, reply_markup=markup)
        self.assertIsNone(message.edit_text.call_args.kwargs["reply_markup"])
        self.assertEqual([c.kwargs["reply_markup"] for c in message.answer.call_args_list], [None, markup])

        message.answer.reset_mock()
        await replace_with_text(message, "short", reply_markup=markup)
        self.assertIs(message.edit_text.call_args.kwargs["reply_markup"], markup)
        message.answer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
