"""Read the JSON object in a Claude answer."""
import json
from typing import Any

_decoder = json.JSONDecoder()


def parse_json_object(text: str) -> dict[str, Any]:
    """Return the first JSON object in ``text``.

    Claude is asked for bare JSON but sometimes wraps it in a Markdown code
    block or adds a sentence. Raises ``ValueError`` if there is no object.
    """
    start = text.find("{")
    while start != -1:
        try:
            return _decoder.raw_decode(text, start)[0]
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
    raise ValueError(f"no JSON object in the answer: {text[:200]!r}")
