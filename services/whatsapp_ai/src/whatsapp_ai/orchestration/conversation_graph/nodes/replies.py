"""Fixed replies, handoffs and the answer to a message's information questions."""

from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.models.domain import AttentionReason, Intent
from whatsapp_ai.orchestration.conversation_graph.intent_rules import (
    ESCALATING_INTENTS,
    first_escalating_intent,
    information_intents,
)
from whatsapp_ai.orchestration.conversation_graph.nodes.base import NodesBase, decided
from whatsapp_ai.orchestration.conversation_graph.state import TurnState, TurnUpdate


class ReplyNodes(NodesBase):
    """Nodes that decide a fixed reply, a handoff, or the information answer."""

    async def greeting(self, state: TurnState) -> TurnUpdate:
        """Decide the fixed greeting reply."""
        context = state["context"]
        return decided(context.reply(Intent.GREETING, localized(Copy.GREETING, context.language)))

    async def thank_you(self, state: TurnState) -> TurnUpdate:
        """Decide the fixed reply to a message that only says thanks (no staff needed)."""
        context = state["context"]
        body = localized(Copy.THANK_YOU, context.language)
        return decided(context.reply(Intent.THANK_YOU, body))

    async def intent_handoff(self, state: TurnState) -> TurnUpdate:
        """Decide a handoff for an intent the AI does not handle.

        Uses the first escalating intent's reason, or unsupported_request otherwise.
        """
        intents = state["intents"]
        intent = first_escalating_intent(intents) or intents[0]
        reason = ESCALATING_INTENTS.get(intent, AttentionReason.UNSUPPORTED_REQUEST)
        return decided(state["context"].handoff(reason, intent))

    async def information_not_shared(self, state: TurnState) -> TurnUpdate:
        """Decide a handoff for an information question this sender may not be answered.

        The reason is lead_pending for an unverified sender, unsupported_request otherwise.
        """
        context = state["context"]
        reason = (
            AttentionReason.UNSUPPORTED_REQUEST
            if context.is_verified_customer
            else AttentionReason.LEAD_PENDING
        )
        return decided(context.handoff(reason, state["intents"][0]))

    async def choice_not_understood(self, state: TurnState) -> TurnUpdate:
        """Decide the fixed reply for a picked choice no selection step handles."""
        context = state["context"]
        return decided(context.reply(None, localized(Copy.CHOICE_NOT_UNDERSTOOD, context.language)))

    # --- Information answers ---------------------------------------------------------

    async def information_answer(self, state: TurnState) -> TurnUpdate:
        """Decide one answer to every information question in the message."""
        intents = information_intents(state["intents"])
        return decided(
            await self._information_answers.answer(state["context"], intents, state["details"])
        )
