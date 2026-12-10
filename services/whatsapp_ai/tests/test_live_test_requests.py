"""The live LLM tests' requests still match the code, checked offline in every CI run."""

import pytest

from services.whatsapp_ai.tests.live.requests import (
    UNAPPROVED_REPLY_CASES,
    gives_saturday_opening,
    saturday_hours_request,
)
from whatsapp_ai.models.domain import Language


@pytest.mark.parametrize(
    ("language", "customer_text"),
    [*UNAPPROVED_REPLY_CASES, *((language, "When do you open?") for language in Language)],
)
def test_live_reply_requests_can_be_built(language: str, customer_text: str) -> None:
    request = saturday_hours_request(language, customer_text)

    assert request.facts and request.customer_text == customer_text


@pytest.mark.parametrize(
    "reply",
    ["We open at 08:00 on Saturday.", "We open at 8:00 on Saturday.", "วันเสาร์เปิด ๐๘:๐๐ น."],
)
def test_the_opening_time_is_found_in_any_form_the_guard_accepts(reply: str) -> None:
    assert gives_saturday_opening(reply)


@pytest.mark.parametrize("reply", ["We open at 9:00 on Saturday.", "We open at 8 on Saturday."])
def test_a_wrong_or_partial_opening_time_is_not_found(reply: str) -> None:
    assert not gives_saturday_opening(reply)
