"""Back to assistant: a customer waiting for staff may return to the AI.

The harness clock is Tuesday 21:30 in Singapore: the studio (open 07:00-21:00 on
weekdays) is closed and the AI answers (off_hours mode).
"""

from datetime import time, timedelta
from pathlib import Path
from typing import Any

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import build_policy, build_request_payload
from services.whatsapp_ai.tests.support.orchestrator_harness import (
    OrchestratorHarness,
    english,
    numbered_lines,
)
from whatsapp_ai.localization.customer_copy import Copy
from whatsapp_ai.models.decisions import ChoiceStyle
from whatsapp_ai.models.domain import AttentionReason, SuppressionReason
from whatsapp_ai.models.studio import AiMode, Audience, OpeningInterval

pytestmark = pytest.mark.anyio

OFFER = english(Copy.BACK_TO_ASSISTANT_OFFER)
BACK = english(Copy.BACK_WITH_ASSISTANT)
BUTTON = english(Copy.BACK_TO_ASSISTANT_BUTTON)
STATE_VERSION = build_request_payload(text="x")["policy_context"]["state_version"]
# What the gateway sends once it gave the chat to staff after the handoff.
TAKEN_OVER: dict[str, Any] = {"human_takeover": True, "state_version": STATE_VERSION + 1}


async def stored_offer(harness: OrchestratorHarness):
    stored = await harness.store.load_state(
        harness.build_request("x").conversation_key, harness.now
    )
    return stored.state.back_to_assistant_offered_at


# --- The offer --------------------------------------------------------------------------


async def test_a_staff_request_offers_the_way_back(harness: OrchestratorHarness) -> None:
    response = await harness.send("STAFF")

    assert response.attention_reason is AttentionReason.HUMAN_REQUESTED
    assert OFFER in response.response.text
    choices = response.response.choices
    assert choices is not None
    assert choices.style is ChoiceStyle.BUTTONS
    assert [(option.id, option.title) for option in choices.options] == [("1", BUTTON)]
    assert choices.text == response.response.text
    assert response.release_human_takeover is False
    assert await stored_offer(harness) == harness.now


async def test_a_message_not_understood_twice_offers_the_way_back(
    harness: OrchestratorHarness,
) -> None:
    harness.llm.classifications.extend([classification("unknown"), classification("unknown")])
    await harness.send("asdfgh")

    response = await harness.send("qwerty")

    assert response.attention_reason is AttentionReason.UNSUPPORTED_REQUEST
    assert OFFER in response.response.text


@pytest.mark.parametrize("intent", ["complaint", "refund_request", "medical_question"])
async def test_handoffs_staff_must_handle_offer_no_way_back(
    harness: OrchestratorHarness, intent: str
) -> None:
    harness.llm.classifications.append(classification(intent))

    response = await harness.send("some text")

    assert OFFER not in response.response.text
    assert response.response.choices is None
    assert await stored_offer(harness) is None


async def test_members_only_studio_offers_unknown_numbers_no_way_back(tmp_path: Path) -> None:
    policy = build_policy(audience=Audience.MEMBERS_ONLY)
    harness = await OrchestratorHarness(tmp_path, policy=policy).start()

    response = await harness.send("STAFF", verified=False)

    assert OFFER not in response.response.text
    assert response.response.choices is None


async def test_with_staff_hours_the_handoff_names_when_the_team_is_back(
    tmp_path: Path,
) -> None:
    team_hours = [
        OpeningInterval(weekday=day, opens_at=time(10), closes_at=time(18)) for day in range(5)
    ]
    harness = await OrchestratorHarness(
        tmp_path, policy=build_policy(staff_hours=team_hours)
    ).start()

    response = await harness.send("STAFF")

    # The studio opens at 07:00 on Wednesday, but the team only at 10:00.
    assert english(Copy.FOLLOW_UP_WHEN_TEAM_BACK, opening="Wednesday 10:00") in (
        response.response.text
    )


async def test_without_staff_hours_the_handoff_names_the_opening(
    harness: OrchestratorHarness,
) -> None:
    response = await harness.send("STAFF")

    assert english(Copy.FOLLOW_UP_AT_OPENING, opening="Wednesday 07:00") in (response.response.text)


# --- Coming back ----------------------------------------------------------------------


@pytest.mark.parametrize("text", ["1", "MENU", "menu"])
async def test_the_button_or_menu_brings_the_customer_back(
    harness: OrchestratorHarness, text: str
) -> None:
    await harness.send("STAFF")

    response = await harness.send(text, **TAKEN_OVER)

    assert response.suppression_reason is None
    # No history here, so the reply opens a new AI session and starts with the disclosure.
    assert response.response.text.endswith(BACK)
    assert response.release_human_takeover is True
    assert response.attention_reason is None
    assert response.response.choices is None
    assert harness.llm.calls == []
    assert await stored_offer(harness) is None


async def test_the_offer_survives_silent_turns_while_staff_own_the_chat(
    harness: OrchestratorHarness,
) -> None:
    await harness.send("STAFF")
    silent = await harness.send("hello?", **TAKEN_OVER)
    harness.now += timedelta(hours=2)

    response = await harness.send("1", **TAKEN_OVER)

    assert silent.suppression_reason is SuppressionReason.HUMAN_TAKEOVER
    assert response.release_human_takeover is True


async def test_after_coming_back_menu_shows_the_menu(harness: OrchestratorHarness) -> None:
    await harness.send("STAFF")
    await harness.send("1", **TAKEN_OVER)

    # The gateway released the chat and raised state_version again.
    response = await harness.send("MENU", state_version=STATE_VERSION + 2)

    assert response.response.text != BACK
    assert numbered_lines(response.response.text)
    assert response.release_human_takeover is False


async def test_without_a_takeover_the_button_needs_no_release(
    harness: OrchestratorHarness,
) -> None:
    await harness.send("STAFF")

    response = await harness.send("1")

    assert response.response.text.endswith(BACK)
    assert response.release_human_takeover is False


async def test_without_a_takeover_menu_shows_the_menu(harness: OrchestratorHarness) -> None:
    await harness.send("STAFF")

    response = await harness.send("MENU")

    assert numbered_lines(response.response.text)
    assert response.release_human_takeover is False


# --- When the way back is closed --------------------------------------------------------


def staff_reply_after(harness: OrchestratorHarness) -> list[dict[str, Any]]:
    sent_at = (harness.now - timedelta(minutes=1)).isoformat()
    return [{"role": "staff", "text": "Hi, Sam here", "sent_at": sent_at}]


async def test_no_way_back_once_staff_replied(harness: OrchestratorHarness) -> None:
    await harness.send("STAFF")
    harness.now += timedelta(minutes=5)

    response = await harness.send("MENU", history=staff_reply_after(harness), **TAKEN_OVER)

    assert response.suppression_reason is SuppressionReason.HUMAN_TAKEOVER
    assert response.release_human_takeover is False


async def test_a_staff_reply_before_the_offer_does_not_count(
    harness: OrchestratorHarness,
) -> None:
    history = staff_reply_after(harness)
    await harness.send("STAFF", history=history)

    response = await harness.send("MENU", history=history, **TAKEN_OVER)

    assert response.release_human_takeover is True


async def test_no_way_back_while_staff_are_active(harness: OrchestratorHarness) -> None:
    await harness.send("STAFF")

    response = await harness.send("1", staff_active=True, **TAKEN_OVER)

    assert response.suppression_reason is SuppressionReason.HUMAN_TAKEOVER


async def test_no_way_back_while_the_team_is_working(harness: OrchestratorHarness) -> None:
    await harness.send("STAFF")
    harness.now += timedelta(hours=12)  # Wednesday 09:30: open, off_hours mode.

    response = await harness.send("1", **TAKEN_OVER)

    assert response.suppression_reason is SuppressionReason.HUMAN_TAKEOVER
    assert response.release_human_takeover is False


async def test_always_mode_lets_the_customer_back_while_open(tmp_path: Path) -> None:
    harness = await OrchestratorHarness(
        tmp_path, policy=build_policy(ai_mode=AiMode.ALWAYS)
    ).start()
    await harness.send("STAFF")
    harness.now += timedelta(hours=12)

    response = await harness.send("1", **TAKEN_OVER)

    assert response.release_human_takeover is True


async def test_no_way_back_while_the_ai_is_paused(harness: OrchestratorHarness) -> None:
    await harness.send("STAFF")

    response = await harness.send("1", ai_paused=True, **TAKEN_OVER)

    assert response.suppression_reason is SuppressionReason.HUMAN_TAKEOVER
    assert response.release_human_takeover is False


async def test_a_pause_ends_the_offer(harness: OrchestratorHarness) -> None:
    await harness.send("STAFF")
    # Staff paused the AI on this chat instead of taking it over.
    await harness.send("hello?", ai_paused=True)

    response = await harness.send("1", **TAKEN_OVER)

    assert response.suppression_reason is SuppressionReason.HUMAN_TAKEOVER
    assert await stored_offer(harness) is None


async def test_other_text_while_staff_own_the_chat_stays_silent(
    harness: OrchestratorHarness,
) -> None:
    await harness.send("STAFF")

    response = await harness.send("2", **TAKEN_OVER)

    assert response.suppression_reason is SuppressionReason.HUMAN_TAKEOVER
    assert await stored_offer(harness) is not None
