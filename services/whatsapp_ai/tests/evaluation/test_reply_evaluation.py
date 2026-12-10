"""Reply evaluation: the cases file loads and the rule checks catch what they should."""

from dataclasses import replace

from services.whatsapp_ai.tools.reply_evaluation.__main__ import (
    CASES_FILE,
    failed_checks,
    load_cases,
)
from whatsapp_ai.models.studio import Tone

CASES = {case.case_id: case for case in load_cases(CASES_FILE)}


def test_every_case_loads_with_a_unique_id() -> None:
    assert len(CASES) == len(load_cases(CASES_FILE))
    assert "hours_friendly" in CASES


def test_good_reply_passes() -> None:
    reply = "On Saturday we're open 08:00-18:00."
    assert failed_checks(CASES["hours_friendly"], reply, None) == []


def test_robotic_wording_fails() -> None:
    reply = "Based on the information provided, we open 08:00-18:00."
    assert failed_checks(CASES["hours_friendly"], reply, None)


def test_claiming_or_refusing_a_booking_fails() -> None:
    case = CASES["asks_to_book_in_info_reply"]
    for reply in ("I've booked you in!", "I can't make the booking myself, sorry."):
        assert failed_checks(case, reply, None), reply


def test_emoji_limit_follows_the_tone() -> None:
    case = CASES["hours_friendly"]
    reply = "We're open 08:00-18:00 😊"
    assert failed_checks(case, reply, None) == []
    professional = replace(case, request=replace(case.request, tone=Tone.PROFESSIONAL))
    assert failed_checks(professional, reply, None)


def test_unexpected_rejection_fails() -> None:
    failures = failed_checks(CASES["spots_single_digit"], "5 spots", "ungrounded_number")
    assert failures == ["expected accepted, got ungrounded_number"]
