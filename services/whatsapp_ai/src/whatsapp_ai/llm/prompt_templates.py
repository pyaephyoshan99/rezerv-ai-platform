"""Loads versioned prompt templates from whatsapp_ai/llm/prompts/.

A changed prompt gets a new version file, so logs and evaluations can tell versions apart.
"""

from functools import cache
from pathlib import Path

_PROMPTS_DIRECTORY = Path(__file__).parent / "prompts"

CLASSIFICATION_PROMPT = "classification_v10"
REPLY_GENERATION_PROMPT = "reply_generation_v10"
COPY_TRANSLATION_PROMPT = "copy_translation_v1"


@cache
def load_prompt(name: str) -> str:
    """Return the text of prompts/<name>.txt, read once and cached for the process.

    Args:
        name: A versioned prompt name such as CLASSIFICATION_PROMPT, without ".txt".
    """
    return (_PROMPTS_DIRECTORY / f"{name}.txt").read_text(encoding="utf-8")
