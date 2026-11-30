"""Generates docs/conversation-graph.md from the compiled conversation graph.

Run after changing nodes or edges, and commit the result:

    uv run python -m services.whatsapp_ai.tests.support.conversation_graph_diagram

services/whatsapp_ai/tests/test_conversation_graph.py fails while the committed diagram is out of date.
"""

from pathlib import Path

from services.whatsapp_ai.tests.fakes.fake_llm import FakeLLMClient
from services.whatsapp_ai.tests.fakes.fake_translation_store import FakeTranslationStore
from whatsapp_ai.llm.classifier import IntentClassifier
from whatsapp_ai.llm.reply_generator import GroundedReplyGenerator
from whatsapp_ai.localization.copy_translator import CopyTranslator
from whatsapp_ai.localization.fixed_text_translations import FixedTextTranslations
from whatsapp_ai.orchestration.conversation_graph.graph import build_conversation_graph
from whatsapp_ai.orchestration.conversation_graph.nodes import ConversationNodes
from whatsapp_ai.orchestration.information.answers import InformationAnswers

DIAGRAM_PATH = Path(__file__).resolve().parents[4] / "docs" / "conversation-graph.md"

_HEADER = """\
# Conversation Graph (generated)

Generated from `services/whatsapp_ai/src/whatsapp_ai/orchestration/conversation_graph/` by
`uv run python -m services.whatsapp_ai.tests.support.conversation_graph_diagram`. Do not edit by hand.

Solid arrows always happen. Dotted arrows are decided in code by
`edges.py`. Every message starts at `commands`; the
turn ends as soon as a node decides it. The LLM is called by `classify`, the information
answers and the short explanations workflows write. For what each step does and the
rules around the graph, see [architecture.md](architecture.md#conversation-graph-langgraph).

"""


def render_conversation_graph_mermaid() -> str:
    """Mermaid source of the compiled graph, drawn with fakes (drawing calls nothing)."""
    llm = FakeLLMClient()
    nodes = ConversationNodes(
        IntentClassifier(llm),
        InformationAnswers(GroundedReplyGenerator(llm)),
        FixedTextTranslations(CopyTranslator(llm), FakeTranslationStore()),
    )
    return build_conversation_graph(nodes).get_graph().draw_mermaid()


def render_diagram_document() -> str:
    """The full Markdown file: the header, then the Mermaid block."""
    return f"{_HEADER}```mermaid\n{render_conversation_graph_mermaid().strip()}\n```\n"


if __name__ == "__main__":
    DIAGRAM_PATH.write_text(render_diagram_document(), encoding="utf-8")
    print(f"Wrote {DIAGRAM_PATH}")
