"""What flows between the nodes of the conversation graph during one message turn.

The graph state lives for one turn only. What must survive between messages (workflow
state, offered choices, language) is `ConversationState`, which the orchestrator loads
before the graph runs and saves afterwards with the outcome, in one transaction. The
graph therefore has no LangGraph checkpointer: one store, one source of truth.
"""

from typing import Any, NotRequired, TypedDict

from whatsapp_ai.models.classification import ExtractedDetails
from whatsapp_ai.models.decisions import Decision
from whatsapp_ai.models.domain import Intent
from whatsapp_ai.orchestration.conversation_graph.text_commands import Confirmation
from whatsapp_ai.orchestration.turn_context import TurnContext


class TurnState(TypedDict):
    """The graph state of one message turn; optional keys appear as nodes set them."""

    # The turn so far: text, language and conversation state, as updated by each node.
    context: TurnContext
    # Set by classification or a main-menu choice, most important first; read by the
    # intent routing. Never empty.
    intents: NotRequired[tuple[Intent, ...]]
    details: NotRequired[ExtractedDetails]
    # Set when the customer answered something offered earlier.
    choice_id: NotRequired[str]
    confirmation: NotRequired[Confirmation]
    # Set when YES answers a booking or cancellation question that timed out.
    expired_yes: NotRequired[bool]
    # Set when the text answers a new lead's name or email question.
    lead_detail: NotRequired[bool]
    # Set by the node that decided the turn; the graph ends as soon as it is present.
    decision: NotRequired[Decision]


# What a node returns: only the keys it changed. LangGraph merges it into TurnState.
type TurnUpdate = dict[str, Any]
