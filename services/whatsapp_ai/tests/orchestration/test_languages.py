"""Latin-script languages end to end."""

import pytest

from services.whatsapp_ai.tests.fakes.fake_llm import classification
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness
from whatsapp_ai.localization.customer_copy import Copy, localized

pytestmark = pytest.mark.anyio


async def test_indonesian_customer_gets_indonesian_fixed_text(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("greeting", language="id"))

    response = await harness.send("Halo, selamat malam")

    assert response.language == "id"
    assert response.response.text.startswith(
        localized(Copy.WELCOME_LINE, "id", studio="Test Studio")
        + "\n\n"
        + localized(Copy.WELCOME, "id")
    )
    assert localized(Copy.STAFF_INSTRUCTION, "id") not in response.response.text


async def test_commands_keep_the_conversation_language(harness: OrchestratorHarness) -> None:
    harness.llm.classifications.append(classification("greeting", language="fil"))
    await harness.send("Magandang gabi po")

    menu = await harness.send("MENU")

    assert menu.language == "fil"
    assert localized(Copy.MENU_HEADER, "fil") in menu.response.text
