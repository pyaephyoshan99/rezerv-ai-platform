"""AI disclosure, STAFF line, opening line and handoff text."""

from datetime import timedelta
from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import build_policy
from services.whatsapp_ai.tests.support.orchestrator_harness import (
    DISCLOSURE,
    HANDOFF,
    STAFF_LINE,
    WELCOME,
    OrchestratorHarness,
    history_with_recent_ai_reply,
)
from whatsapp_ai.models.studio import AiMode

pytestmark = pytest.mark.anyio


async def test_session_starting_with_hi_gets_one_welcome(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("greeting"))

    response = await harness.send("hi")
    text = response.response.text

    assert text == WELCOME  # Not the opening line, disclosure and greeting stacked.
    assert "Rezerv AI" in text  # The welcome is the AI disclosure.
    assert text.count("👋") == 1
    assert text.count("STAFF") == 1
    assert STAFF_LINE not in text
    assert response.disclosure_required
    assert response.ai_generated
    assert response.marker_preference == "Rezerv AI"


async def test_first_reply_of_session_mentions_staff_once_via_the_disclosure(
    harness: OrchestratorHarness,
) -> None:
    text = (await harness.send("MENU")).response.text

    assert text.startswith(DISCLOSURE)
    assert STAFF_LINE not in text
    assert text.count("STAFF") >= 1


async def test_no_disclosure_after_a_recent_delivered_ai_reply(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("greeting"))

    response = await harness.send("hi", history=history_with_recent_ai_reply(harness))

    assert DISCLOSURE not in response.response.text
    assert not response.disclosure_required
    assert "STAFF" not in response.response.text  # An ordinary answer does not repeat it.


async def test_later_handoff_ends_with_the_staff_line(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("refund_request"))

    response = await harness.send("I want a refund", history=history_with_recent_ai_reply(harness))

    assert response.attention_reason is not None
    assert response.response.text.endswith(STAFF_LINE)


async def test_later_message_not_understood_ends_with_the_staff_line(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.append(classification("unknown"))

    response = await harness.send("asdfgh", history=history_with_recent_ai_reply(harness))

    assert response.attention_reason is None
    assert response.response.text.endswith(STAFF_LINE)


async def test_disclosure_returns_after_staff_message(harness: OrchestratorHarness) -> None:
    history = [
        *history_with_recent_ai_reply(harness),
        {"role": "staff", "text": "Hi, Sam here", "sent_at": harness.now.isoformat()},
    ]
    harness.llm.classifications.append(classification("greeting"))

    response = await harness.send("thanks", history=history)

    assert response.disclosure_required


async def test_opening_line_is_not_added_before_the_disclosure(tmp_path: Path) -> None:
    # The disclosure already greets; the opening line belongs to the welcome only.
    policy = build_policy(opening_lines={"en": "Welcome to Test Studio!"})
    harness = await OrchestratorHarness(tmp_path, policy=policy).start()

    text = (await harness.send("MENU")).response.text

    assert text.startswith(DISCLOSURE)
    assert "Welcome to Test Studio!" not in text


async def test_opening_line_replaces_the_first_line_of_the_welcome(tmp_path: Path) -> None:
    policy = build_policy(opening_lines={"en": "Sawasdee and welcome to Test Studio!"})
    harness = await OrchestratorHarness(tmp_path, policy=policy).start()
    harness.llm.classifications.append(classification("greeting"))

    text = (await harness.send("hi")).response.text

    assert text.startswith("Sawasdee and welcome to Test Studio!\n\nI'm Rezerv AI")
    assert DISCLOSURE not in text


async def test_handoff_while_open_has_no_follow_up_line(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(
        tmp_path, policy=build_policy(ai_mode=AiMode.ALWAYS)
    ).start()
    harness.now -= timedelta(hours=3)  # Open.

    text = (await harness.send("STAFF")).response.text

    assert HANDOFF in text
    assert "when we open" not in text


async def test_handoff_when_gateway_says_open_has_no_follow_up_line(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(
        tmp_path, policy=build_policy(ai_mode=AiMode.ALWAYS)
    ).start()

    text = (await harness.send("STAFF", business_hours_state="open")).response.text

    assert HANDOFF in text
    assert "when we open" not in text


async def test_handoff_without_known_hours_says_when_available(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(tmp_path, policy=build_policy(opening_hours=[])).start()

    text = (await harness.send("STAFF")).response.text

    assert "follow up when they're available" in text


async def test_closed_handoff_names_next_opening_from_trusted_hours(
    harness: OrchestratorHarness,
) -> None:
    text = (await harness.send("STAFF")).response.text

    assert "when we open at Wednesday 07:00" in text
