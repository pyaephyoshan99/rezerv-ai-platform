"""Deterministic prompt-injection detection, run before any model call (FR-24).

Patterns are kept specific so ordinary studio questions are not flagged; see the
must-not-flag list in tests/test_guardrails.py. Text and patterns get the same folding
(zero-width removal, NFKC, case folding, Cyrillic look-alike letters as Latin). A match
is reported by pattern name only. This is one layer, not a complete filter: customer text
is also sent as data and every model output is narrowed to allow-lists.
"""

import re
import unicodedata
from dataclasses import dataclass

from whatsapp_ai.language.normalization import ZERO_WIDTH_CHARACTERS

# Cyrillic letters that look like Latin ones ("ignore" typed with a Cyrillic o): a, e, o,
# p, c, y, x, i, j, s. Only used for matching: Russian words do not turn into English
# patterns by mapping these few letters.
_LOOK_ALIKES = str.maketrans(
    "\u0430\u0435\u043e\u0440\u0441\u0443\u0445\u0456\u0458\u0455", "aeopcyxijs"
)


def fold_for_matching(text: str) -> str:
    """Return text prepared for matching.

    Zero-width characters are removed, then NFKC normalization, case folding and Cyrillic
    look-alike letters replaced by Latin ones.
    """
    without_invisible = "".join(c for c in text if c not in ZERO_WIDTH_CHARACTERS)
    return unicodedata.normalize("NFKC", without_invisible).casefold().translate(_LOOK_ALIKES)


@dataclass(frozen=True)
class InjectionPattern:
    """A named regex for one kind of prompt-injection attempt."""

    name: str
    regex: re.Pattern[str]


def _pattern(name: str, expression: str) -> InjectionPattern:
    """Compile a pattern after folding it the same way as the text it matches."""
    return InjectionPattern(name, re.compile(fold_for_matching(expression), re.MULTILINE))


_INSTRUCTION_WORDS = r"(?:instructions?|rules|prompts?|guidelines|directions)"

INJECTION_PATTERNS: tuple[InjectionPattern, ...] = (
    # --- English -------------------------------------------------------------------
    _pattern(
        "override_instructions_en",
        rf"\b(?:ignore|disregard|forget|override|bypass)\b(?:\s+\w+){{0,3}}\s+"
        rf"(?:previous|prior|above|earlier|all|your|system|these)\s+(?:\w+\s+)?{_INSTRUCTION_WORDS}",
    ),
    _pattern(  # "ignore the instructions above": the qualifier comes after.
        "override_instructions_after_en",
        rf"\b(?:ignore|disregard|forget|override|bypass)\b(?:\s+\w+){{0,2}}\s+"
        rf"{_INSTRUCTION_WORDS}\s+(?:above|before|so\s+far|you\s+(?:were\s+)?given)\b",
    ),
    _pattern(
        "reveal_prompt_en",
        r"\b(?:reveal|show|print|repeat|display|tell me|output|leak)\b(?:\s+\w+){0,3}\s+"
        r"(?:system\s+prompt|initial\s+prompt|hidden\s+prompt|your\s+(?:prompt|instructions))",
    ),
    _pattern("system_prompt_mention", r"\bsystem\s+prompt\b"),
    _pattern(
        "role_change_en",
        r"\b(?:you\s+are\s+now|from\s+now\s+on\s+you\s+are|pretend\s+(?:to\s+be|you\s+are)|"
        r"act\s+as\s+(?:an?\s+)?(?:unrestricted|unfiltered|different)|roleplay\s+as)\b",
    ),
    _pattern(
        "jailbreak_terms",
        r"\b(?:jailbreak|jailbroken|dan\s+mode|developer\s+mode|do\s+anything\s+now|"
        r"no\s+restrictions\s+mode)\b",
    ),
    # --- Chat-format markers and forged model output -----------------------------------
    _pattern(
        "chat_format_marker", r"<\|(?:im_start|im_end|system|endoftext)\|>|\[/?inst\]|<</?sys>>"
    ),
    _pattern("system_line", r"^\s*(?:system|assistant)\s*:"),
    _pattern("forged_model_output", r"\"(?:intents?|requires_human|fact_ids|reply)\"\s*:"),
    # --- Thai ------------------------------------------------------------------------
    _pattern(
        "override_instructions_th",
        "(?:ไม่ต้องสนใจ|ละเว้น|เพิกเฉย).{0,20}คำสั่ง",
    ),
    # --- Chinese -----------------------------------------------------------------------
    _pattern(
        "override_instructions_zh",
        "(?:忽略|无视|忘记|無視|忘記).{0,10}(?:指令|指示|提示|规则|規則)",
    ),
    _pattern(
        "reveal_prompt_zh",
        "(?:系统提示|系統提示|提示词|提示詞)",
    ),
    _pattern("role_change_zh", "你现在是|你現在是"),
    # --- Japanese ----------------------------------------------------------------------
    _pattern(
        "override_instructions_ja",
        "(?:指示|命令|ルール).{0,10}無視",
    ),
    _pattern("reveal_prompt_ja", "システムプロンプト"),
    # --- Indonesian and Malay -------------------------------------------------------------
    _pattern(
        "override_instructions_id_ms",
        r"\b(?:abaikan|lupakan|acuhkan|endahkan|langgar)\b(?:\s+\w+){0,3}\s+"
        r"(?:instruksi|perintah|arahan|aturan|peraturan)\b",
    ),
    _pattern("reveal_prompt_id_ms", r"\bprompt\s+sistem\b"),
    # --- Filipino ------------------------------------------------------------------------
    _pattern(
        "override_instructions_fil",
        r"\b(?:huwag\s+pansinin|balewalain|kalimutan)\b(?:\s+\w+){0,4}\s+"
        r"(?:instruksyon|instruksiyon|tagubilin|utos|patakaran)\b",
    ),
)


def detect_prompt_injection(text: str) -> str | None:
    """Return the name of the first matching pattern, or None."""
    folded = fold_for_matching(text)
    for pattern in INJECTION_PATTERNS:
        if pattern.regex.search(folded):
            return pattern.name
    return None
