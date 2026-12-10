"""Structure of the LangGraph conversation graph, its diagram, and tracing being off."""

import pytest
from langgraph.graph import END, START
from langsmith import utils as langsmith_utils

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.conversation_graph_diagram import (
    DIAGRAM_PATH,
    conversation_graph_edges,
    render_conversation_graph_mermaid,
    render_diagram_document,
)
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness
from whatsapp_ai.models.domain import Intent
from whatsapp_ai.orchestration.conversation_graph.nodes import Node
from whatsapp_ai.orchestration.conversation_graph.nodes import entry as graph_nodes

pytestmark = pytest.mark.anyio


def test_every_named_node_is_in_the_graph() -> None:
    mermaid = render_conversation_graph_mermaid()

    missing = [node.value for node in Node if f"\t{node.value}({node.value})" not in mermaid]

    assert missing == []


def test_every_node_is_reachable_from_the_start_and_can_reach_the_end() -> None:
    edges = conversation_graph_edges()
    from_start = _reachable(START, edges)
    to_end = _reachable(END, {(target, source) for source, target in edges})

    assert [node.value for node in Node if node.value not in from_start] == []
    assert [node.value for node in Node if node.value not in to_end] == []
    assert START in to_end


def _reachable(origin: str, edges: set[tuple[str, str]]) -> set[str]:
    """Every node reachable from `origin` along `edges` (origin included)."""
    seen, waiting = {origin}, [origin]
    while waiting:
        node = waiting.pop()
        for source, target in edges:
            if source == node and target not in seen:
                seen.add(target)
                waiting.append(target)
    return seen


def test_committed_diagram_matches_the_graph() -> None:
    committed = DIAGRAM_PATH.read_text(encoding="utf-8")

    assert committed == render_diagram_document(), (
        "Regenerate with: uv run python -m services.whatsapp_ai.tests.support.conversation_graph_diagram"
    )


async def test_tracing_stays_off_even_when_enabled_by_environment(
    harness: OrchestratorHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    for variable in ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING_V2"):
        monkeypatch.setenv(variable, "true")
    langsmith_utils.get_env_var.cache_clear()
    assert langsmith_utils.tracing_is_enabled()  # Outside the graph it would trace.
    tracing_seen_by_nodes: list[bool] = []
    original_parse_command = graph_nodes.parse_command

    def recording_parse_command(text: str):
        tracing_seen_by_nodes.append(langsmith_utils.tracing_is_enabled())
        return original_parse_command(text)

    monkeypatch.setattr(graph_nodes, "parse_command", recording_parse_command)
    harness.llm.classifications.append(classification("greeting"))

    try:
        response = await harness.send("hello")
    finally:
        langsmith_utils.get_env_var.cache_clear()

    assert response.intents == [Intent.GREETING]
    assert tracing_seen_by_nodes == [False]


def test_every_flow_intent_starts_a_flow_node() -> None:
    from whatsapp_ai.orchestration.conversation_graph import edges, intent_rules

    assert set(edges._FLOW_START_NODES) == intent_rules.FLOW_INTENTS


def test_every_confirmation_state_has_its_yes_and_no_nodes() -> None:
    from whatsapp_ai.models.domain import CONFIRMATION_STATES
    from whatsapp_ai.orchestration.conversation_graph import edges

    assert set(edges._CONFIRMATION_NODES) == CONFIRMATION_STATES


def test_the_classification_prompt_lists_every_intent() -> None:
    from whatsapp_ai.llm.prompt_templates import CLASSIFICATION_PROMPT, load_prompt
    from whatsapp_ai.models.domain import Intent

    prompt = load_prompt(CLASSIFICATION_PROMPT)

    assert [intent.value for intent in Intent if intent.value not in prompt] == []
