"""AI Agent settings from the Rezerv dashboard (docs/ai-agent-settings.md)."""

from datetime import time, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.factories import build_policy
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness
from whatsapp_ai.models.domain import AttentionReason, SuppressionReason
from whatsapp_ai.models.studio import (
    Audience,
    OpeningInterval,
    ReplyLanguage,
    StudioPolicy,
    Tone,
)

pytestmark = pytest.mark.anyio

# The harness clock is Tuesday 21:30 in Singapore (closed); three hours earlier it is open.
OPEN_HOURS_SHIFT = timedelta(hours=3)


async def started(tmp_path: Path, **policy: object) -> OrchestratorHarness:
    """A started harness whose studio has the given policy settings."""
    return await OrchestratorHarness(tmp_path, policy=build_policy(**policy)).start()


async def send_received_earlier(
    harness: OrchestratorHarness, text: str, waited: timedelta, **options: object
):
    """Send `text` as a message that reached the gateway `waited` ago."""
    request = harness.build_request(text, **options)
    request = request.model_copy(update={"received_at": harness.now - waited})
    return await harness.orchestrator.process(request)


# --- Policy fields --------------------------------------------------------------------


def policy_values(**fields: object) -> dict:
    """The fields of the test policy as a profile would send them, with overrides."""
    return {**build_policy().model_dump(), **fields}


@pytest.mark.parametrize(
    ("sent", "tone"),
    [
        ("friendly", Tone.FRIENDLY),
        ("professional", Tone.PROFESSIONAL),
        ("short_and_simple", Tone.SHORT_AND_SIMPLE),
        ("short_friendly", Tone.FRIENDLY),  # Names from before the settings page.
        ("formal", Tone.PROFESSIONAL),
    ],
)
def test_tones_old_and_new_are_accepted(sent: str, tone: Tone) -> None:
    assert StudioPolicy.model_validate(policy_values(tone=sent)).tone is tone


def test_an_unknown_tone_is_rejected() -> None:
    with pytest.raises(ValidationError):
        StudioPolicy.model_validate(policy_values(tone="loud"))


def test_a_profile_without_the_new_settings_keeps_todays_behaviour() -> None:
    policy = build_policy()

    assert policy.staff_hours is None
    assert policy.staff_backup_minutes is None
    assert policy.audience is None
    assert policy.handover_when_upset is True
    assert policy.reply_language is ReplyLanguage.CLIENT
    assert policy.extra_knowledge is None


def test_blank_extra_knowledge_counts_as_none() -> None:
    assert build_policy(extra_knowledge="   ").extra_knowledge is None


def test_extra_knowledge_has_a_length_limit() -> None:
    with pytest.raises(ValidationError):
        build_policy(extra_knowledge="x" * 2001)


# --- When the AI replies --------------------------------------------------------------


async def test_custom_staff_hours_let_the_ai_reply_while_the_studio_is_open(
    tmp_path: Path,
) -> None:
    team_hours = [OpeningInterval(weekday=1, opens_at=time(9), closes_at=time(17))]
    harness = await started(tmp_path, staff_hours=team_hours)
    harness.now -= OPEN_HOURS_SHIFT  # 18:30: the studio is open, the team has gone.
    harness.llm.classifications.append(classification("greeting"))

    # The gateway's open state follows the opening hours, so it does not count here.
    response = await harness.send("hi", business_hours_state="open")

    assert response.suppression_reason is None
    assert response.response.type == "text"


async def test_custom_staff_hours_keep_the_ai_quiet_while_the_team_works(
    tmp_path: Path,
) -> None:
    team_hours = [OpeningInterval(weekday=1, opens_at=time(9), closes_at=time(17))]
    harness = await started(tmp_path, staff_hours=team_hours)
    harness.now -= timedelta(hours=9)  # 12:30.

    response = await harness.send("hi")

    assert response.suppression_reason is SuppressionReason.STAFF_HOURS


async def test_the_ai_backs_up_a_team_that_did_not_reply_in_time(tmp_path: Path) -> None:
    harness = await started(tmp_path, staff_backup_minutes=10)
    harness.now -= OPEN_HOURS_SHIFT
    harness.llm.classifications.append(classification("greeting"))

    response = await send_received_earlier(harness, "hi", timedelta(minutes=11))

    assert response.suppression_reason is None
    assert response.response.type == "text"


async def test_the_ai_waits_while_the_backup_time_has_not_passed(tmp_path: Path) -> None:
    harness = await started(tmp_path, staff_backup_minutes=10)
    harness.now -= OPEN_HOURS_SHIFT

    response = await send_received_earlier(harness, "hi", timedelta(minutes=5))

    assert response.suppression_reason is SuppressionReason.STAFF_HOURS
    assert harness.llm.calls == []


async def test_a_staff_reply_after_the_message_means_no_backup(tmp_path: Path) -> None:
    harness = await started(tmp_path, staff_backup_minutes=10)
    harness.now -= OPEN_HOURS_SHIFT
    staff_reply = {
        "role": "staff",
        "text": "On it!",
        "sent_at": (harness.now - timedelta(minutes=2)).isoformat(),
    }

    response = await send_received_earlier(
        harness, "hi", timedelta(minutes=11), history=[staff_reply]
    )

    assert response.suppression_reason is SuppressionReason.STAFF_HOURS


async def test_without_a_backup_setting_a_waiting_message_stays_with_the_team(
    tmp_path: Path,
) -> None:
    harness = await started(tmp_path)
    harness.now -= OPEN_HOURS_SHIFT

    response = await send_received_earlier(harness, "hi", timedelta(hours=2))

    assert response.suppression_reason is SuppressionReason.STAFF_HOURS


async def test_backup_never_overrides_staff_ownership(tmp_path: Path) -> None:
    harness = await started(tmp_path, staff_backup_minutes=10)
    harness.now -= OPEN_HOURS_SHIFT

    response = await send_received_earlier(
        harness, "hi", timedelta(minutes=11), human_takeover=True
    )

    assert response.suppression_reason is SuppressionReason.HUMAN_TAKEOVER


# --- Who the AI talks to --------------------------------------------------------------


async def test_members_only_hands_unknown_numbers_to_staff_without_the_model(
    tmp_path: Path,
) -> None:
    harness = await started(tmp_path, audience=Audience.MEMBERS_ONLY)

    response = await harness.send("Do you have towels?", verified=False)

    assert response.attention_reason is AttentionReason.LEAD_PENDING
    assert harness.llm.calls == []


async def test_members_only_still_answers_members(tmp_path: Path) -> None:
    harness = await started(tmp_path, audience=Audience.MEMBERS_ONLY)
    harness.llm.classifications.append(classification("greeting"))

    response = await harness.send("hi")

    assert response.attention_reason is None
    assert response.response.type == "text"


async def test_everyone_answers_unknown_numbers_with_studio_information(
    tmp_path: Path,
) -> None:
    harness = await started(tmp_path, audience=Audience.EVERYONE, public_faq_for_unverified=False)
    harness.llm.classifications.append(classification("faq"))
    harness.llm.replies.append(
        {"reply": "Towels are free.", "fact_ids": ["faq_towels"], "language": "en"}
    )

    response = await harness.send("Do you have towels?", verified=False)

    assert response.attention_reason is None
    assert "Towels are free." in response.response.text


# --- Handover and always-staff topics -------------------------------------------------


@pytest.mark.parametrize(
    ("intent", "reason"),
    [
        ("membership_freeze", AttentionReason.MEMBERSHIP_FREEZE),
        ("payment_problem", AttentionReason.PAYMENT_PROBLEM),
    ],
)
async def test_freezes_and_payment_problems_always_go_to_staff(
    harness: OrchestratorHarness, intent: str, reason: AttentionReason
) -> None:
    harness.llm.classifications.append(classification(intent))

    response = await harness.send("some text")

    assert response.attention_reason is reason


async def test_an_upset_client_is_answered_when_the_studio_turned_that_handover_off(
    tmp_path: Path,
) -> None:
    harness = await started(tmp_path, handover_when_upset=False)
    harness.llm.classifications.append(classification("greeting", sentiment="negative"))

    response = await harness.send("hi...")

    assert response.attention_reason is None
    assert response.response.type == "text"


async def test_always_staff_topics_still_go_to_staff_when_upset_handover_is_off(
    tmp_path: Path,
) -> None:
    harness = await started(tmp_path, handover_when_upset=False)
    harness.llm.classifications.append(classification("complaint", sentiment="negative"))

    response = await harness.send("This is unacceptable")

    assert response.attention_reason is AttentionReason.COMPLAINT


# --- How it sounds --------------------------------------------------------------------


async def test_english_only_replies_in_english_to_any_language(tmp_path: Path) -> None:
    harness = await started(tmp_path, reply_language=ReplyLanguage.ENGLISH)
    harness.llm.classifications.append(classification("greeting", language="th"))

    response = await harness.send("สวัสดีค่ะ")

    assert response.language == "en"


async def test_the_reply_writer_gets_the_tone_and_the_studio_notes(tmp_path: Path) -> None:
    harness = await started(
        tmp_path, tone=Tone.SHORT_AND_SIMPLE, extra_knowledge="Grip socks are required."
    )
    harness.llm.classifications.append(classification("faq"))
    harness.llm.replies.append(
        {"reply": "Grip socks are required.", "fact_ids": ["studio_notes"], "language": "en"}
    )

    await harness.send("Do I need socks?")
    reply_call = next(call for call in harness.llm.calls if call.purpose == "reply_generation")

    assert reply_call.payload["tone"] == "short_and_simple"
    assert {"id": "studio_notes", "text": "Studio notes: Grip socks are required."} in (
        reply_call.payload["facts"]
    )


@pytest.mark.parametrize(
    ("url", "kept"),
    [("https://studio.example.com/privacy", True), ("http://studio.example.com/privacy", False)],
)
def test_privacy_link_must_be_https(url: str, kept: bool) -> None:
    policy = build_policy(privacy_url=url)

    assert (policy.privacy_url is not None) is kept
