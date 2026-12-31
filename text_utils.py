"""Centralised user-text sanitisation for Discord Markdown and button labels.

Both private setup previews and published results use these helpers so user-controlled
names, skill names, and comments can never inject headings, blockquotes, fake result lines,
or mentions into the bot's messages.
"""

from __future__ import annotations

import unicodedata

# Characters with special meaning in Discord's Markdown dialect (plus '<' and '>' so
# angle-bracket constructs such as <@123> mentions or <https://...> links cannot form).
_MARKDOWN_SPECIAL = frozenset("\\`*_~|[]#><")

COMMENT_MAX_LENGTH = 1000
COMMENT_MAX_LINES = 20


def _strip_control_chars(value: str, *, keep_newlines: bool) -> str:
    cleaned: list[str] = []
    for ch in value:
        if ch in ("\n", "\r", "\u2028", "\u2029", "\x0b", "\x0c"):
            # Preserve word boundaries: line breaks become spaces for single-line fields.
            cleaned.append(ch if keep_newlines else " ")
            continue
        category = unicodedata.category(ch)
        # Drop other control (Cc) characters so a field cannot smuggle terminal/escape controls.
        if category == "Cc":
            continue
        cleaned.append(ch)
    return "".join(cleaned)


def clean_inline(value: str | None) -> str:
    """Collapse a single-line field to one trimmed line of plain text without controls."""
    if not value:
        return ""
    text = _strip_control_chars(value.replace("\r\n", "\n").replace("\r", "\n"), keep_newlines=False)
    return " ".join(text.split())


def clean_multiline(
    value: str | None, *, max_length: int = COMMENT_MAX_LENGTH, max_lines: int = COMMENT_MAX_LINES
) -> str:
    """Normalise a multiline comment, bounding its length and line count."""
    if not value:
        return ""
    text = _strip_control_chars(value.replace("\r\n", "\n").replace("\r", "\n"), keep_newlines=True)
    lines = [line.strip() for line in text.split("\n")][:max_lines]
    cleaned = "\n".join(lines).strip()
    if len(cleaned) > max_length:
        cleaned = cleaned[: max_length - 1].rstrip() + "…"
    return cleaned


def escape_markdown(text: str) -> str:
    """Escape Markdown metacharacters (and angle brackets) in already-cleaned text."""
    return "".join("\\" + ch if ch in _MARKDOWN_SPECIAL else ch for ch in text)


def escape_inline(value: str | None) -> str:
    """Clean a single-line user value and escape Markdown for embedding inside bold labels."""
    return escape_markdown(clean_inline(value))


def format_comment(comment: str | None, *, label: str = "Test") -> str:
    """Render a user comment in a bounded blockquote so it cannot impersonate bot lines.

    Every line is prefixed with ``> `` and escaped, so even blank or ``#`` lines stay quoted.
    Returns an empty string when the comment has no visible content.
    """
    cleaned = clean_multiline(comment)
    if not cleaned:
        return ""
    quoted = "\n".join("> " + escape_markdown(line) if line else ">" for line in cleaned.split("\n"))
    return f"**{escape_markdown(label)}:**\n{quoted}"


def button_label(text: str, *, limit: int = 80) -> str:
    """Return a single-line, control-free button label that fits Discord's limit."""
    cleaned = clean_inline(text)
    if len(cleaned) <= limit:
        return cleaned or "Roll"
    return cleaned[: limit - 1].rstrip() + "…"
