"""Send free text (notes, Claude answers) safely through Telegram's HTML mode.

Telegram rejects a message when the text holds an unescaped ``<`` or is longer
than 4096 characters, so free text is escaped and long text is split.
"""
import html

from aiogram.types import InlineKeyboardMarkup, Message

# Telegram allows 4096 characters; leave room for a short header.
MAX_PART_LENGTH = 4000


def escape(text: object) -> str:
    """Escape ``text`` for a message sent with ParseMode.HTML."""
    return html.escape(str(text), quote=False)


def _length(text: str) -> int:
    """Length as Telegram counts it: in UTF-16 units, so most emoji count as 2."""
    return len(text.encode("utf-16-le")) // 2


def split_text(text: str, limit: int = MAX_PART_LENGTH) -> list[str]:
    """Split ``text`` into parts of at most ``limit``, at a line or word end if possible."""
    parts: list[str] = []
    while _length(text) > limit:
        end = limit
        while (excess := _length(text[:end]) - limit) > 0:
            end -= (excess + 1) // 2  # a character counts as at most 2
        cut = max(text.rfind("\n", 0, end), text.rfind(" ", 0, end))
        # No line or word end in the second half: cut inside the word.
        if cut < end // 2:
            cut = end
        parts.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text or not parts:
        parts.append(text)
    return parts


def html_parts(text: str, header: str = "") -> list[str]:
    """Escaped message texts for ``text``; ``header`` is HTML and goes before the first part."""
    first, *rest = split_text(text)
    return [header + escape(first), *(escape(part) for part in rest)]


async def replace_with_text(
    message: Message,
    text: str,
    header: str = "",
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Replace the bot's own ``message`` with ``text``; extra parts follow as new messages.

    ``reply_markup`` goes under the last part.
    """
    first, *rest = html_parts(text, header)
    await message.edit_text(first, reply_markup=None if rest else reply_markup)
    for i, part in enumerate(rest, 1):
        await message.answer(part, reply_markup=reply_markup if i == len(rest) else None)
