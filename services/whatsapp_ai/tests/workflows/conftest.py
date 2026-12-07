"""The workflow tests' harness: two classes, two bookings and two credit packages."""

from pathlib import Path

import pytest

from services.whatsapp_ai.tests.fakes.fake_business_tools import FakeBusinessTools
from services.whatsapp_ai.tests.support.factories import (
    build_booking,
    build_occurrence,
    build_package,
)
from services.whatsapp_ai.tests.support.orchestrator_harness import OrchestratorHarness


@pytest.fixture
async def harness(tmp_path: Path) -> OrchestratorHarness:
    """The harness with two classes, two bookings and two credit packages."""
    tools = FakeBusinessTools(
        occurrences=[build_occurrence("occ_1", 12), build_occurrence("occ_2", 36)],
        bookings=[build_booking("bk_1", 20), build_booking("bk_2", 44)],
        packages=[build_package("pkg_5", 5, "100.00"), build_package("pkg_10", 10, "180.00")],
    )
    return await OrchestratorHarness(tmp_path, tools=tools).start()
