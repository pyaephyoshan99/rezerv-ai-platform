"""Spots left in one class or several, and suggestions when nothing matches."""

from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_business_tools import FakeBusinessTools
from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import (
    build_occurrence,
)
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness, english
from services.whatsapp_ai.tests.workflows.helpers import written
from whatsapp_ai.localization.customer_copy import Copy
from whatsapp_ai.models.business import BusinessOperation
from whatsapp_ai.models.domain import AttentionReason, Intent, WorkflowState

pytestmark = pytest.mark.anyio


async def test_availability_with_one_match_answers_directly(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(
        classification("class_availability", date="2026-11-04", time="09:30")
    )

    response = await harness.send("Any spots tomorrow 9:30?")

    assert response.intents == [Intent.CLASS_AVAILABILITY]
    assert "Spots left: 5" in response.response.text
    assert harness.llm.purposes() == ["classification"]


async def test_availability_with_several_matches_answers_every_class_at_once(
    harness: OrchestratorHarness,
) -> None:
    harness.tools.spots_by_occurrence["occ_2"] = 0
    harness.llm.classifications.append(classification("class_availability"))

    response = await harness.send("How many spots left for each class?")

    text = response.response.text
    assert "Spots left: 5" in text  # occ_1
    assert "Fully booked" in text  # occ_2
    assert response.workflow_state is WorkflowState.IDLE  # No numbered choice to pick from.
    checked = [
        call.arguments["occurrence_id"]
        for call in harness.tools.calls_to(BusinessOperation.CHECK_AVAILABILITY)
    ]
    assert sorted(checked) == ["occ_1", "occ_2"]


async def test_availability_checks_at_most_nine_classes(harness: OrchestratorHarness) -> None:
    harness.tools.occurrences = [build_occurrence(f"occ_{n}", 12 + n) for n in range(12)]
    harness.llm.classifications.append(classification("class_availability"))

    await harness.send("Any spots this week?")

    assert len(harness.tools.calls_to(BusinessOperation.CHECK_AVAILABILITY)) == 9


async def test_availability_tool_failure_hands_off(harness: OrchestratorHarness) -> None:
    harness.tools.failing.add(BusinessOperation.CHECK_AVAILABILITY)
    harness.llm.classifications.append(classification("class_availability"))

    response = await harness.send("Is yoga full?")

    assert response.attention_reason is AttentionReason.TOOL_FAILURE
    assert response.workflow_state is WorkflowState.HUMAN_HANDOFF


async def test_availability_without_match_suggests_upcoming_classes(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("class_availability", class_name="Boxing"))
    harness.llm.replies.append(written("No boxing, but here's what's coming up:", "no_match"))

    response = await harness.send("Is boxing full?")

    assert response.attention_reason is None
    assert response.workflow_state is WorkflowState.IDLE
    assert "No boxing, but here's what's coming up:" in response.response.text
    assert "Spots left: 5" in response.response.text


async def test_availability_without_any_class_says_so(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(tmp_path, tools=FakeBusinessTools()).start()
    harness.llm.classifications.append(classification("class_availability", class_name="Boxing"))

    response = await harness.send("Is boxing full?")

    assert english(Copy.NO_MATCHING_CLASSES) in response.response.text
