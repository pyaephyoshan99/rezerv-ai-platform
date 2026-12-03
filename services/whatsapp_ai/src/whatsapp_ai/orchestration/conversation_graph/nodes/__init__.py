"""The steps of the conversation graph (FR-01 steps 6 to 11).

Each node reads the turn state and returns only what it changed. A node that decides
the turn returns a `decision`, and the graph then ends. Entry nodes run in order:
commands -> input guardrails -> pending reply -> classification. Flow nodes are thin:
the business rules stay in `orchestration/workflows` and `orchestration/information`, and
the intent rules (escalation, information, flows) in `intent_rules.py`.

A message may ask several things: classification returns every intent in it. All
information questions are answered in one reply; at most one flow starts per message,
with the answers placed before its numbered list.

The LLM is called by `classify`, the information answers and the short explanations
workflows write (`TurnContext.written_reply`). Fixed-text translation is prepared before
the graph runs (see graph.py) and again in `classify` for a newly detected language.
Every routing choice is made in code (see edges.py); model output never picks a step on
its own.

The nodes are split by area; `ConversationNodes` combines them, one method per `Node`:
- base.py: the Node names, `decided` and what every node shares;
- entry.py: commands, input guardrails, pending reply, classify, menu selection;
- replies.py: fixed replies, handoffs and the information answer;
- flows.py: booking, cancellation and credit purchase;
- leads.py: the new-lead questions.
"""

from whatsapp_ai.orchestration.conversation_graph.nodes.base import Node, decided
from whatsapp_ai.orchestration.conversation_graph.nodes.entry import EntryNodes
from whatsapp_ai.orchestration.conversation_graph.nodes.flows import FlowNodes
from whatsapp_ai.orchestration.conversation_graph.nodes.leads import LeadNodes
from whatsapp_ai.orchestration.conversation_graph.nodes.replies import ReplyNodes

__all__ = ["ConversationNodes", "Node", "decided"]


class ConversationNodes(EntryNodes, ReplyNodes, FlowNodes, LeadNodes):
    """The node functions of the conversation graph, one method per `Node` name.

    graph.py registers each `Node` by looking up the method of the same name here.
    """
