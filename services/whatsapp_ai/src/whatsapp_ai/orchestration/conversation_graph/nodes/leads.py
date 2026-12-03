"""The new-lead questions for an unknown number: consent, name, then email."""

import logging

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.models.classification import ClassificationResult
from whatsapp_ai.models.decisions import Decision, HandoffStyle
from whatsapp_ai.models.domain import AttentionReason, Sentiment
from whatsapp_ai.orchestration.conversation_graph.intent_rules import (
    answer_escalation_reason,
    first_escalating_intent,
)
from whatsapp_ai.orchestration.conversation_graph.nodes.base import NodesBase, decided
from whatsapp_ai.orchestration.conversation_graph.state import TurnState, TurnUpdate
from whatsapp_ai.orchestration.conversation_graph.text_commands import is_skip
from whatsapp_ai.orchestration.turn_context import TurnContext
from whatsapp_ai.orchestration.workflows import leads

logger = logging.getLogger(__name__)


class LeadNodes(NodesBase):
    """The steps that save a new lead, each answer straight to Rezerv."""

    async def lead_consent_given(self, state: TurnState) -> TurnUpdate:
        """Lead step 2 (YES): create the lead and decide the name question."""
        return decided(await leads.consent_given(state["context"]))

    async def lead_consent_refused(self, state: TurnState) -> TurnUpdate:
        """Lead step 2 (NO): decide the usual handoff; nothing is saved."""
        return decided(leads.consent_refused(state["context"]))

    async def lead_name(self, state: TurnState) -> TurnUpdate:
        """Lead step 3: save the name and decide the email question.

        A message for staff instead of a name ("this is so annoying") is handed off and
        never saved as the name. When the studio does not hand upset clients over, a
        negative answer is asked again instead: it is not a name either.
        """
        context = state["context"]
        classification = await self._classify_lead_answer(context)
        if handoff := _lead_answer_handoff(context, classification):
            return decided(handoff)
        if classification is not None and classification.sentiment is Sentiment.NEGATIVE:
            return decided(leads.ask_name_again(context))
        return decided(await leads.name_given(context))

    async def lead_email(self, state: TurnState) -> TurnUpdate:
        """Lead step 4: save the email (or skip it) and decide the handoff with the lead.

        Text that is neither an email address nor SKIP is handed off when it is a message
        for staff, instead of asking for the email again.
        """
        context = state["context"]
        skipped = is_skip(context.text)
        if not skipped and not leads.is_plausible_email(context.text.strip()):
            classification = await self._classify_lead_answer(context)
            if handoff := _lead_answer_handoff(context, classification):
                return decided(handoff)
        return decided(await leads.email_given(context, skipped=skipped))

    async def _classify_lead_answer(self, context: TurnContext) -> ClassificationResult | None:
        """Classify the answer to a lead question, or None when an LLM limit is reached.

        The reply language is kept: a name says nothing about the language.
        """
        if context.llm_limit is not None:
            return None
        return await self._classifier.classify(
            context.text,
            context.request.recent_messages,
            context.state.language,
            context.studio_local_now,
        )


def _lead_answer_handoff(
    context: TurnContext, classification: ClassificationResult | None
) -> Decision | None:
    """A handoff when the answer to a lead question is a message for staff, else None.

    The answer was classified like any message: suspected prompt injection, a request for
    a person, another always-staff topic or negative sentiment (when the studio hands
    upset clients over) stops the flow. Without a classification (an LLM limit, or a
    failed call) the answer is used as before.
    """
    if classification is None:
        return None
    if classification.suspected_prompt_injection:
        logger.warning("prompt_injection_suspected", extra=log_fields(pattern="model"))
        return leads.stopped_for_staff(
            context, AttentionReason.SUSPECTED_PROMPT_INJECTION, None, style=HandoffStyle.NEUTRAL
        )
    reason = answer_escalation_reason(classification, context.policy.handover_when_upset)
    if reason is None:
        return None
    logger.info("lead_answer_handed_off", extra=log_fields(reason=reason.value))
    return leads.stopped_for_staff(context, reason, first_escalating_intent(classification.intents))
