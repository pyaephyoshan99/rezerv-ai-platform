"""The conversation graph: every message turn runs through this LangGraph StateGraph.

    commands -> input_guardrails -> pending_reply -+-> classify -------+-> answer or flow start
                                                   +-> menu_selection -+
                                                   +-> selection or YES/NO step of a flow
                                                   +-> name or email step of a new lead

A lead_pending handoff becomes the new lead's consent question after the graph, when the
sender may be asked (workflows/leads.py).

Each entry node either decides the turn (the graph ends) or hands on to the next. Flow
nodes always decide. The full diagram, generated from this code, is
docs/conversation-graph.md.

The graph is compiled once and is stateless between turns (no checkpointer); the
orchestrator owns persistence, deduplication, the conversation lease and the deadline.
"""

import logging
from dataclasses import replace

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langsmith import tracing_context

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.integrations.business_tools import BusinessToolError
from whatsapp_ai.llm.classifier import IntentClassifier
from whatsapp_ai.llm.reply_generator import GroundedReplyGenerator
from whatsapp_ai.localization.fixed_text_translations import FixedTextTranslations
from whatsapp_ai.models.business import CheckoutStatus
from whatsapp_ai.models.decisions import Decision
from whatsapp_ai.models.domain import Intent, WorkflowState
from whatsapp_ai.orchestration.conversation_graph import edges
from whatsapp_ai.orchestration.conversation_graph.nodes import ConversationNodes, Node
from whatsapp_ai.orchestration.conversation_graph.state import TurnState
from whatsapp_ai.orchestration.conversation_graph.text_commands import parse_command
from whatsapp_ai.orchestration.information.answers import InformationAnswers
from whatsapp_ai.orchestration.turn_context import TurnContext
from whatsapp_ai.orchestration.workflows import leads, payments

logger = logging.getLogger(__name__)

# Entry nodes hand the turn on; every other node decides it and leads straight to END.
_ENTRY_NODES = (
    Node.COMMANDS,
    Node.INPUT_GUARDRAILS,
    Node.PENDING_REPLY,
    Node.CLASSIFY,
    Node.MENU_SELECTION,
)
_DECIDING_NODES = tuple(node for node in Node if node not in _ENTRY_NODES)


def build_conversation_graph(nodes: ConversationNodes) -> CompiledStateGraph:
    """Wire the nodes and routing rules into a compiled graph named "conversation".

    Each node is registered under its `Node` name and bound to the method of the same
    name on `nodes`.
    """
    graph = StateGraph(TurnState)
    for node in (*_ENTRY_NODES, *_DECIDING_NODES):
        graph.add_node(node.value, getattr(nodes, node.value))

    graph.add_edge(START, Node.COMMANDS)
    graph.add_conditional_edges(
        Node.COMMANDS,
        edges.end_if_decided(Node.INPUT_GUARDRAILS),
        [END, Node.INPUT_GUARDRAILS],
    )
    graph.add_conditional_edges(
        Node.INPUT_GUARDRAILS,
        edges.end_if_decided(Node.PENDING_REPLY),
        [END, Node.PENDING_REPLY],
    )
    graph.add_conditional_edges(
        Node.PENDING_REPLY, edges.after_pending_reply, edges.PENDING_REPLY_DESTINATIONS
    )
    graph.add_conditional_edges(
        Node.CLASSIFY, edges.after_classify, [END, *edges.INTENT_DESTINATIONS]
    )
    graph.add_conditional_edges(Node.MENU_SELECTION, edges.intent_node, edges.INTENT_DESTINATIONS)
    for node in _DECIDING_NODES:
        graph.add_edge(node, END)
    return graph.compile(name="conversation")


class ConversationGraph:
    """Decides what to do with one message by running the conversation graph."""

    def __init__(
        self,
        classifier: IntentClassifier,
        reply_writer: GroundedReplyGenerator,
        fixed_text: FixedTextTranslations,
    ) -> None:
        self._fixed_text = fixed_text
        # Set on every turn's context: information answers and workflow explanations
        # both write through TurnContext.written_reply.
        self._reply_writer = reply_writer
        self._graph = build_conversation_graph(
            ConversationNodes(classifier, InformationAnswers(), fixed_text)
        )

    async def decide(self, context: TurnContext) -> Decision:
        """Run the graph for one turn and return the decision it reached.

        Fixed text for the conversation language is prepared first. LangSmith tracing is
        always disabled. A `BusinessToolError` from any node becomes a handoff with
        tool_failure, or write_outcome_unknown when a business write of this turn may have
        happened (`TurnContext.failure_reason`). The decision reports every intent of the
        message, not only the one it acted on.
        """
        # A conversation already in a translated language (e.g. after a restart) needs its
        # fixed text before commands or menus run.
        await self._fixed_text.prepare(context.language, context.text)
        context = replace(context, reply_writer=self._reply_writer)
        # A checkout link is out: ask the backend whether it was paid (payments.py).
        # STAFF and MENU always work, so they skip the check.
        checkout = None
        if parse_command(context.text) is None:
            checkout = await payments.awaited_checkout(context)
        try:
            if checkout is not None and checkout.status is CheckoutStatus.PAID:
                # Answered before the graph, so before its prompt-injection guard: no reply
                # is written by the LLM here (fixed text and handoffs only).
                return await payments.payment_received(replace(context, reply_writer=None))
            if checkout is not None:
                context = payments.without_expired_checkout(context, checkout)
            # Never trace: a LangSmith trace would send customer text off-site, whatever
            # LANGSMITH_* or LANGCHAIN_* variables happen to be set.
            with tracing_context(enabled=False):
                final_state = await self._graph.ainvoke({"context": context})
        except BusinessToolError as error:
            reason = context.failure_reason()
            logger.warning(
                "business_tool_failed",
                extra=log_fields(
                    operation=error.operation.value,
                    kind=error.kind.value,
                    attention_reason=reason.value,
                ),
            )
            return context.handoff(reason, None)
        decision = with_every_intent(final_state["decision"], final_state.get("intents", ()))
        decision = leads.ask_consent_instead_of_handoff(final_state["context"], decision)
        if checkout is not None and checkout.status is CheckoutStatus.PENDING:
            decision = payments.while_payment_pending(context, checkout, decision)
        elif (
            checkout is None and context.state.workflow_state is WorkflowState.CHECKOUT_LINK_ISSUED
        ):
            # The payment could not be checked this time: keep waiting for it.
            decision = payments.with_checkout_tracked(context, decision)
        return decision


def with_every_intent(decision: Decision, message_intents: tuple[Intent, ...]) -> Decision:
    """Return the decision listing every intent of the message, the one it acted on first.

    For "how much is a class, and book me into yoga" the booking flow acts on book_class,
    so the intents are book_class, pricing. A decision for no intent (a menu, silence, a
    suspected prompt injection) stays without intents.
    """
    if not decision.intents:
        return decision
    acted_on = decision.intents[0]
    others = tuple(intent for intent in message_intents if intent != acted_on)
    return replace(decision, intents=(acted_on, *others))
