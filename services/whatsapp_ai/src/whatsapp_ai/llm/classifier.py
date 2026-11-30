"""Intent classification of free text with the controlled LLM (FR-02)."""

import json
from datetime import datetime

from whatsapp_ai.llm.client import LLMClient, LLMError
from whatsapp_ai.llm.prompt_templates import CLASSIFICATION_PROMPT, load_prompt
from whatsapp_ai.models.classification import ClassificationResult, interpret_classification
from whatsapp_ai.models.domain import LanguageCode
from whatsapp_ai.models.requests import HistoryMessage


class IntentClassifier:
    """Asks the LLM what a customer's free-text message wants (intent, language, sentiment)."""

    def __init__(self, llm_client: LLMClient) -> None:
        self._llm_client = llm_client

    async def classify(
        self,
        customer_text: str,
        recent_messages: list[HistoryMessage],
        conversation_language: LanguageCode | None,
        studio_local_now: datetime,
    ) -> ClassificationResult:
        """Classify one customer message in the context of the recent conversation.

        Never raises for a model failure: a failed or unusable call returns a result with
        intent unknown and the failure set, and invalid fields are narrowed to safe values.

        Args:
            customer_text: The message to classify. Sent as JSON data, never as instructions.
            recent_messages: Earlier delivered messages, oldest first, for context.
            conversation_language: The language the conversation is already in, or None
                when not yet known.
            studio_local_now: The studio's current local time, so the model can resolve
                relative dates such as "tomorrow".
        """
        # Customer text and history travel as JSON data, never inside the instructions.
        user_content = json.dumps(
            {
                "studio_local_now": studio_local_now.strftime("%Y-%m-%d %A %H:%M"),
                "conversation_language": conversation_language,
                "recent_messages": [
                    {"role": message.role.value, "text": message.text}
                    for message in recent_messages
                ],
                "customer_message": customer_text,
            },
            ensure_ascii=False,
        )
        try:
            output = await self._llm_client.complete_json(
                purpose="classification",
                system_prompt=load_prompt(CLASSIFICATION_PROMPT),
                user_content=user_content,
            )
        except LLMError as error:
            return ClassificationResult.failed(error.failure)
        return interpret_classification(output)
