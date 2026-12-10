"""Requests the live LLM tests send, built here so offline tests can build them too.

The live tests never run in CI. Building their requests in an ordinary test makes a
renamed enum member or a changed request field fail CI instead of the next live run.
"""

from whatsapp_ai.guardrails.grounding import _numbers as grounded_numbers
from whatsapp_ai.llm.reply_generator import ReplyRequest
from whatsapp_ai.models.business import TrustedFact
from whatsapp_ai.models.domain import Intent
from whatsapp_ai.models.studio import Tone

SATURDAY_OPENING = "08:00"
SATURDAY_HOURS = TrustedFact("hours_5", f"Saturday: {SATURDAY_OPENING}-18:00")

# A reply in a language without prewritten text must use the customer's script and
# declare the language, so the customer's own question is passed.
UNAPPROVED_REPLY_CASES = [
    ("ko", "토요일에 몇 시에 문 열어요?"),
    ("es", "¿A qué hora abren el sábado?"),
]


def gives_saturday_opening(reply: str) -> bool:
    """Whether the reply states the Saturday opening time, in any form the guard accepts.

    Compared the way the grounding guard compares numbers: "8:00" and "08:00" are the
    same time, and Thai or full-width digits count as their ASCII digits.
    """
    return grounded_numbers(SATURDAY_OPENING) <= grounded_numbers(reply)


def saturday_hours_request(language: str, customer_text: str) -> ReplyRequest:
    """A reply request answering "when do you open on Saturday?" from one hours fact."""
    return ReplyRequest(
        intents=(Intent.BUSINESS_HOURS,),
        language=language,
        tone=Tone.SHORT_AND_SIMPLE,
        facts=[SATURDAY_HOURS],
        customer_text=customer_text,
        recent_messages=[],
    )
