"""Script-based language detection (FR-03).

Customers may write in any language. The script of the text is a stronger signal than
the model's opinion, so it overrules a model answer it contradicts. Rules:
- Thai and kana scripts identify their language directly.
- Han characters without kana are Chinese, unless the model says Japanese.
- In mixed text the non-Latin script wins.
- Any other non-Latin script (Hangul, Devanagari, Arabic...): the model names the
  language, unless it names a prewritten language written in a different script.
- Latin text may be English, Indonesian, Malay, Filipino, Spanish... The script cannot
  tell these apart, so the model's answer decides (never Thai, Chinese or Japanese).
- Text without letters (digits, emoji) keeps the conversation language.

Scripts come from Unicode character names, so every script is recognized without
per-language tables.
"""

import unicodedata
from collections import Counter

from whatsapp_ai.models.domain import (
    LATIN_SCRIPT_LANGUAGES,
    Language,
    has_prewritten_text,
    normalize_language_code,
)

LATIN = "LATIN"
HAN = "HAN"
KANA = "KANA"
THAI = "THAI"
# Prewritten languages whose script is not Latin: a model answer naming one of these is
# wrong for text in any other script.
_NON_LATIN_PREWRITTEN = frozenset({Language.THAI, Language.CHINESE, Language.JAPANESE})
# Unicode name prefixes that do not match the script name.
_SCRIPT_ALIASES = {
    "CJK": HAN,
    "HIRAGANA": KANA,
    "KATAKANA": KANA,
    "KATAKANA-HIRAGANA": KANA,  # The prolonged sound mark.
    "IDEOGRAPHIC": HAN,  # The iteration mark.
    "HALFWIDTH": KANA,  # Halfwidth katakana; halfwidth Hangul is too rare to matter.
    "FULLWIDTH": LATIN,
}
# The prewritten language each script implies on its own. Latin stands for any Latin-script
# language; resolve_language chooses among them.
_SCRIPT_LANGUAGES = {
    KANA: Language.JAPANESE,
    HAN: Language.CHINESE,
    THAI: Language.THAI,
    LATIN: Language.ENGLISH,
}


def script_of(character: str) -> str | None:
    """The script of a letter ("LATIN", "HANGUL", "DEVANAGARI"...), or None."""
    if not character.isalpha():
        return None
    name = unicodedata.name(character, "")
    if not name:
        return None
    first_word = name.split(" ", 1)[0]
    return _SCRIPT_ALIASES.get(first_word, first_word)


def count_scripts(text: str) -> Counter[str]:
    """Return how many letters of each script the text contains."""
    return Counter(script for character in text if (script := script_of(character)))


def dominant_script(text: str) -> str | None:
    """The script of most letters, with any non-Latin script winning over Latin."""
    scripts = count_scripts(text)
    if not scripts:
        return None
    if scripts[KANA]:
        return KANA
    non_latin = {script: count for script, count in scripts.items() if script != LATIN}
    if non_latin:
        return max(non_latin, key=non_latin.__getitem__)
    return LATIN


def detect_script_language(text: str) -> Language | None:
    """The prewritten language the script alone implies, or None.

    Latin text returns English as the representative Latin-script language, and other
    scripts return None: only the model can name those languages.
    """
    script = dominant_script(text)
    return _SCRIPT_LANGUAGES.get(script) if script else None


def resolve_language(
    text: str,
    model_language: str | None,
    conversation_language: str | None,
) -> str:
    """Return the language to answer in, following the rules in the module docstring.

    Args:
        text: The customer's message.
        model_language: The language code the model classified, or None.
        conversation_language: The language stored for the conversation, or None.

    Returns:
        A lowercase language code; English when nothing better is known.
    """
    script = dominant_script(text)
    if script is None:
        return conversation_language or model_language or Language.ENGLISH
    if script == HAN and model_language == Language.JAPANESE:
        return Language.JAPANESE
    script_language = detect_script_language(text)
    if script == LATIN:
        if model_language is not None and model_language not in _NON_LATIN_PREWRITTEN:
            return model_language
        if conversation_language in LATIN_SCRIPT_LANGUAGES:
            return conversation_language
        return Language.ENGLISH
    if script_language is not None:
        return script_language
    # Another script: only the model can name the language.
    if model_language is not None and not has_prewritten_text(model_language):
        return model_language
    if conversation_language is not None and not has_prewritten_text(conversation_language):
        return conversation_language
    return Language.ENGLISH


def reply_matches_language(
    reply: str,
    expected: str,
    customer_text: str = "",
    declared_language: str | None = None,
) -> bool:
    """True when the dominant script of a generated reply fits the expected language.

    For a language without prewritten text the expected script is unknown, so the reply
    must use the script the customer wrote in. A customer writing in Latin letters may
    be romanizing (Korean typed as "annyeong"), so any script is accepted then; the
    grounding check compares the language the model declares instead.

    Japanese text usually contains kana, and Han characters alone read as Chinese. A
    short Japanese answer can be kanji only, though ("土曜日: 08:00-18:00"), so a reply
    without kana counts as Japanese when the model declares it wrote Japanese, as
    customer text does (`resolve_language`).

    Args:
        reply: The generated reply.
        expected: The language code the reply must be written in.
        customer_text: The customer's message, compared by script for languages
            without prewritten text.
        declared_language: The language the model says it wrote in, if known.
    """
    scripts = count_scripts(reply)
    if not scripts:
        return False
    if expected == Language.JAPANESE:
        if scripts[KANA] == 0 and normalize_language_code(declared_language) != expected:
            return False
        return scripts[KANA] + scripts[HAN] > 0 and (scripts[KANA] + scripts[HAN] >= scripts[LATIN])
    if expected == Language.CHINESE:
        return scripts[KANA] == 0 and scripts[HAN] >= scripts[LATIN]
    if expected == Language.THAI:
        # Its script must dominate; Latin names and units may appear.
        return scripts[THAI] >= scripts[LATIN]
    if expected in LATIN_SCRIPT_LANGUAGES:
        return sum(count for script, count in scripts.items() if script != LATIN) == 0
    customer_script = dominant_script(customer_text)
    if customer_script is None or customer_script == LATIN:
        return True  # Nothing to compare by script; grounding checks the declared language.
    return dominant_script(reply) == customer_script
