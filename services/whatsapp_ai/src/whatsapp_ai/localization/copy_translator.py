"""Machine translation of the English fixed text into one language, with the LLM.

Either every message (a language without prewritten text) or only the messages a
prewritten language leaves out in customer_copy.yaml.

Only the English fixed text is sent, never customer text. The messages are split into a
few small batches translated in parallel, which is faster than one large request and
stays within the output-token limit.

A translation is returned only after code checks it with the same rules as the prewritten
file (every message, same placeholders, command words such as YES and STAFF kept) and,
for a non-Latin language, that it is written in the customer's script.
"""

import asyncio
import json
import logging
import re

from pydantic import BaseModel, ConfigDict, ValidationError

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.language.detection import LATIN, count_scripts, dominant_script
from whatsapp_ai.llm.client import LLMClient, LLMError
from whatsapp_ai.llm.prompt_templates import COPY_TRANSLATION_PROMPT, load_prompt
from whatsapp_ai.localization.customer_copy import (
    COMMAND_WORDS,
    Copy,
    TranslatedCopy,
    english_source_texts,
    gap_translation_problems,
    message_problems,
    translation_problems,
)
from whatsapp_ai.models.domain import LanguageCode

logger = logging.getLogger(__name__)

# More failing messages than this share rejects the whole translation (it is retried later);
# fewer keep the translation, with English for the failing messages only.
MAX_FAILING_SHARE = 0.25
BATCH_SIZE = 10  # Messages per model call; batches run in parallel.
# Room for a batch of about ten short messages in any script, plus the model's thinking.
# Replies keep the smaller configured limit (LLM_MAX_OUTPUT_TOKENS).
TRANSLATION_MAX_OUTPUT_TOKENS = 2000

_WEEKDAY_ID_PREFIX = "weekday_"
_PLACEHOLDER_OR_COMMAND = re.compile(r"\{\w+\}|\b(?:" + "|".join(COMMAND_WORDS) + r")\b")


class _RawTranslation(BaseModel):
    """The model's answer for one batch: translated text by id. Other fields are ignored."""

    model_config = ConfigDict(extra="ignore")

    texts: dict[str, str]


class CopyTranslator:
    """Translates every English fixed message into one language with the LLM."""

    def __init__(self, llm_client: LLMClient) -> None:
        self._llm_client = llm_client

    async def translate(
        self, language: LanguageCode, expected_script: str | None
    ) -> TranslatedCopy | None:
        """Return every fixed message in `language`, or None when it is unusable.

        A message that breaks a rule (a placeholder or command word lost, or the wrong
        script) stays in English, so one bad message does not leave the whole language in
        English. None when more than MAX_FAILING_SHARE of the messages break a rule or
        the weekday names are unusable.

        Args:
            language: The language to translate into.
            expected_script: The script the customer writes in (e.g. from
                dominant_script), or None. When it is non-Latin, every message must be
                written mostly in it.
        """
        texts = await self._translate_texts(language, source_texts())
        if texts is None:
            return None
        messages = {key: texts.get(key.value, "") for key in Copy}
        problems = [problem for key in Copy for problem in message_problems(key, messages[key])]
        problems += _script_problems(messages, expected_script)
        failing = {Copy(problem.split(":", 1)[0]) for problem in problems}
        translation = TranslatedCopy(
            messages=messages,
            weekday_names=tuple(texts.get(f"{_WEEKDAY_ID_PREFIX}{day}", "") for day in range(7)),
        )
        if len(failing) > MAX_FAILING_SHARE * len(Copy):
            _rejected(language, problems)
            return None
        english, _ = english_source_texts()
        translation = TranslatedCopy(
            messages={
                key: english[key] if key in failing else text for key, text in messages.items()
            },
            weekday_names=translation.weekday_names,
        )
        if _rejected(language, translation_problems(translation)):
            return None  # The weekday names are unusable.
        if failing:
            logger.warning(
                "fixed_text_translation_partly_english",
                extra=log_fields(language=language, messages=len(failing), first=problems[0]),
            )
        return translation

    async def translate_messages(
        self, language: LanguageCode, keys: tuple[Copy, ...], expected_script: str | None
    ) -> dict[Copy, str] | None:
        """Return the given messages in prewritten `language`, or None when unusable.

        For the messages customer_copy.yaml leaves out in that language; the same checks
        as `translate` apply.
        """
        english, _ = english_source_texts()
        texts = await self._translate_texts(language, {key.value: english[key] for key in keys})
        if texts is None:
            return None
        messages = {key: texts.get(key.value, "") for key in keys}
        problems = gap_translation_problems(language, messages)
        problems += _script_problems(messages, expected_script)
        return None if _rejected(language, problems) else messages

    async def _translate_texts(
        self, language: LanguageCode, source: dict[str, str]
    ) -> dict[str, str] | None:
        """Translate English texts by id in parallel batches; None when any call fails."""
        ids = list(source)
        batches = [ids[start : start + BATCH_SIZE] for start in range(0, len(ids), BATCH_SIZE)]
        try:
            results = await asyncio.gather(
                *(self._translate(language, {i: source[i] for i in batch}) for batch in batches)
            )
        except (LLMError, ValidationError):
            logger.warning("fixed_text_translation_failed", extra=log_fields(language=language))
            return None
        return {text_id: text for batch in results for text_id, text in batch.items()}

    async def _translate(self, language: LanguageCode, texts: dict[str, str]) -> dict[str, str]:
        """Translate one batch of English texts by id.

        Raises:
            LLMError: When the model call fails.
            ValidationError: When the answer has no `texts` mapping of strings.
        """
        output = await self._llm_client.complete_json(
            purpose="copy_translation",
            system_prompt=load_prompt(COPY_TRANSLATION_PROMPT),
            user_content=json.dumps({"language": language, "texts": texts}, ensure_ascii=False),
            max_output_tokens=TRANSLATION_MAX_OUTPUT_TOKENS,
        )
        return _RawTranslation.model_validate(output).texts


def source_texts() -> dict[str, str]:
    """Every English text that is translated, by id: messages plus weekday names."""
    messages, weekday_names = english_source_texts()
    texts = {key.value: text for key, text in messages.items()}
    texts |= {f"{_WEEKDAY_ID_PREFIX}{day}": name for day, name in enumerate(weekday_names)}
    return texts


def _script_problems(messages: dict[Copy, str], expected_script: str | None) -> list[str]:
    """Return the messages not written in the customer's script, when it is non-Latin."""
    if expected_script is None or expected_script == LATIN:
        return []
    return [
        f"{key.value}: not written in {expected_script}"
        for key, text in messages.items()
        if not _is_written_in(text, expected_script)
    ]


def _rejected(language: LanguageCode, problems: list[str]) -> bool:
    """Log and return True when a translation has problems."""
    if problems:
        logger.warning(
            "fixed_text_translation_rejected",
            extra=log_fields(language=language, problems=len(problems), first=problems[0]),
        )
    return bool(problems)


def _is_written_in(text: str, script: str) -> bool:
    """Whether `text` is mostly written in `script`.

    Placeholders and command words are Latin by design, so they are ignored; a brand
    name such as "Rezerv AI" may stay in Latin letters.
    """
    remaining = _PLACEHOLDER_OR_COMMAND.sub("", text)
    scripts = count_scripts(remaining)
    if not scripts:
        return True
    return dominant_script(remaining) == script and scripts[script] >= scripts[LATIN]
