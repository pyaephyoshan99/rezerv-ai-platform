"""Text cleanup applied to every customer message before it is used (FR-03)."""

import re
import unicodedata

# Zero-width and invisible formatting characters, written as escapes on purpose.
ZERO_WIDTH_CHARACTERS = frozenset(
    {
        "\u200b",  # zero width space
        "\u200c",  # zero width non-joiner
        "\u200d",  # zero width joiner
        "\u2060",  # word joiner
        "\ufeff",  # byte order mark / zero width no-break space
        "\u00ad",  # soft hyphen
    }
)
_HORIZONTAL_WHITESPACE = re.compile(r"[^\S\n]+")
_REPEATED_NEWLINES = re.compile(r"\n{3,}")


def remove_invisible_characters(text: str) -> str:
    """Drop zero-width characters and control characters, keeping newlines."""
    return "".join(
        character
        for character in text
        if character not in ZERO_WIDTH_CHARACTERS
        and (character == "\n" or unicodedata.category(character) != "Cc")
    )


def normalize_text(text: str) -> str:
    """NFC, invisible characters removed, whitespace collapsed, trimmed."""
    cleaned = remove_invisible_characters(text.replace("\r\n", "\n").replace("\r", "\n"))
    cleaned = unicodedata.normalize("NFC", cleaned)
    cleaned = _HORIZONTAL_WHITESPACE.sub(" ", cleaned)
    cleaned = _REPEATED_NEWLINES.sub("\n\n", cleaned)
    return "\n".join(line.strip() for line in cleaned.split("\n")).strip()
