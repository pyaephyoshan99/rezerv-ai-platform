"""Helpers shared by the workflow tests."""

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness


def written(text: str, *fact_ids: str) -> dict[str, object]:
    """A scripted reply_generation output citing the given fact ids."""
    return {"reply": text, "fact_ids": list(fact_ids), "language": "en"}


def facts_sent(harness: OrchestratorHarness) -> dict[str, str]:
    """The facts of the last reply_generation call, by id."""
    call = [call for call in harness.llm.calls if call.purpose == "reply_generation"][-1]
    return {fact["id"]: fact["text"] for fact in call.payload["facts"]}


async def start_booking(harness: OrchestratorHarness) -> None:
    """Start the booking flow with a booking request."""
    harness.llm.classifications.append(classification("book_class"))
    await harness.send("I want to book yoga")
