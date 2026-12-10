"""Routing rules of the conversation graph: which node runs next.

Every rule here is plain code over the turn state. To add a flow, add its nodes in
nodes/flows.py, a branch here, and register both in graph.py.
"""

from collections.abc import Callable

from langgraph.graph import END

from whatsapp_ai.models.domain import ChoicePurpose, Intent, WorkflowState
from whatsapp_ai.orchestration.conversation_graph.intent_rules import (
    first_escalating_intent,
    first_flow_intent,
    information_intents,
)
from whatsapp_ai.orchestration.conversation_graph.nodes import Node
from whatsapp_ai.orchestration.conversation_graph.state import TurnState
from whatsapp_ai.orchestration.conversation_graph.text_commands import Confirmation

_FLOW_START_NODES: dict[Intent, Node] = {
    Intent.BOOK_CLASS: Node.BOOKING_START,
    Intent.CANCEL_CLASS: Node.CANCELLATION_START,
    Intent.BUY_CREDITS: Node.CREDITS_START,
}
# The YES and NO node of each flow that asks for a confirmation.
_CONFIRMATION_NODES: dict[WorkflowState, tuple[Node, Node]] = {
    WorkflowState.AWAITING_BOOKING_CONFIRMATION: (Node.BOOKING_CONFIRM, Node.BOOKING_DECLINE),
    WorkflowState.AWAITING_CANCELLATION_CONFIRMATION: (
        Node.CANCELLATION_CONFIRM,
        Node.CANCELLATION_DECLINE,
    ),
    WorkflowState.AWAITING_LEAD_CONSENT: (Node.LEAD_CONSENT_GIVEN, Node.LEAD_CONSENT_REFUSED),
}
# The node that takes a new lead's free-text answer in each step.
_LEAD_DETAIL_NODES: dict[WorkflowState, Node] = {
    WorkflowState.AWAITING_LEAD_NAME: Node.LEAD_NAME,
    WorkflowState.AWAITING_LEAD_EMAIL: Node.LEAD_EMAIL,
}
_SELECTION_NODES: dict[ChoicePurpose, Node] = {
    ChoicePurpose.MAIN_MENU: Node.MENU_SELECTION,
    ChoicePurpose.BOOKING: Node.BOOKING_SELECT,
    ChoicePurpose.CANCELLATION: Node.CANCELLATION_SELECT,
    ChoicePurpose.CREDIT_PACKAGE: Node.CREDITS_SELECT,
}
# Possible destinations of each branch, so the drawn graph shows real edges only.
INTENT_DESTINATIONS = [
    Node.GREETING,
    Node.THANK_YOU,
    Node.INTENT_HANDOFF,
    Node.INFORMATION_NOT_SHARED,
    Node.INFORMATION_ANSWER,
    *_FLOW_START_NODES.values(),
]
PENDING_REPLY_DESTINATIONS = [
    END,
    Node.CLASSIFY,
    Node.CHOICE_NOT_UNDERSTOOD,
    Node.CHECK_AGAIN,
    *_SELECTION_NODES.values(),
    *(node for pair in _CONFIRMATION_NODES.values() for node in pair),
    *_LEAD_DETAIL_NODES.values(),
]


def end_if_decided(next_node: Node) -> Callable[[TurnState], str]:
    """Return an edge that ends the turn once a node has decided, otherwise goes on.

    Args:
        next_node: The node to run when the previous node did not decide.

    Returns:
        A routing function named decided_or_<node>, so the diagram shows a readable name.
    """

    def route(state: TurnState) -> str:
        """End the turn when a decision exists, otherwise go to `next_node`."""
        return END if "decision" in state else next_node

    route.__name__ = f"decided_or_{next_node.value}"
    return route


def after_pending_reply(state: TurnState) -> str:
    """Route after pending_reply: end, answer an offered step, or classify the text.

    Returns END when pending_reply decided; the name or email node for a new lead's
    answer; check_again for YES to a question that timed out; the matching YES/NO node
    for a confirmation; the selection node for the
    purpose of the offered choices (choice_not_understood when the purpose is unknown)
    for a picked number; otherwise classify.
    """
    if "decision" in state:
        return END
    if "lead_detail" in state:
        return _LEAD_DETAIL_NODES[state["context"].state.workflow_state]
    if "expired_yes" in state:
        return Node.CHECK_AGAIN
    if "confirmation" in state:
        return confirmation_node(state)
    if "choice_id" in state:
        purpose = state["context"].state.choice_purpose
        return _SELECTION_NODES.get(purpose, Node.CHOICE_NOT_UNDERSTOOD)
    return Node.CLASSIFY


def confirmation_node(state: TurnState) -> Node:
    """Return the confirm or decline node of the flow that asked the YES/NO question.

    A confirmation state no flow owns gets choice_not_understood, never another flow's write.
    """
    nodes = _CONFIRMATION_NODES.get(state["context"].state.workflow_state)
    if nodes is None:
        return Node.CHOICE_NOT_UNDERSTOOD
    yes_node, no_node = nodes
    return yes_node if state["confirmation"] is Confirmation.YES else no_node


def after_classify(state: TurnState) -> str:
    """Route after classify: END when it decided (escalation or injection), else by intent."""
    return END if "decision" in state else intent_node(state)


def intent_node(state: TurnState) -> Node:
    """Return the node that handles the turn's intents.

    An escalating intent goes to intent_handoff, a lone greeting to greeting and a lone
    thank-you to thank_you. Otherwise
    the first flow intent (book, cancel, buy credits) starts its flow, which also answers
    any information questions in the same message. Information questions alone go to
    information_answer (or information_not_shared when this sender may not get studio
    information). Anything else is handed off. Used after classify and after a main-menu
    choice.
    """
    intents = state["intents"]
    if first_escalating_intent(intents):
        return Node.INTENT_HANDOFF
    if intents == (Intent.GREETING,):
        return Node.GREETING
    if intents == (Intent.THANK_YOU,):
        return Node.THANK_YOU
    if flow := first_flow_intent(intents):
        return _FLOW_START_NODES[flow]
    if information_intents(intents):
        if not state["context"].may_share_information:
            return Node.INFORMATION_NOT_SHARED
        return Node.INFORMATION_ANSWER
    return Node.INTENT_HANDOFF
