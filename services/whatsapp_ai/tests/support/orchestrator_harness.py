"""Drives the real Orchestrator with a SQLite store, fakes and a controllable clock."""

import itertools
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from rezerv_common.sql import SqliteDatabase
from services.whatsapp_ai.tests.fakes.fake_business_tools import FakeBusinessTools
from services.whatsapp_ai.tests.fakes.fake_llm import FakeLLMClient
from services.whatsapp_ai.tests.fakes.fake_studio_config import FakeStudioConfig
from services.whatsapp_ai.tests.support.factories import NOW, build_policy, build_request_payload
from whatsapp_ai.integrations.studio_config import (
    CachedStudioConfigProvider,
    StudioConfigProvider,
)
from whatsapp_ai.llm.classifier import IntentClassifier
from whatsapp_ai.llm.reply_generator import GroundedReplyGenerator
from whatsapp_ai.localization.copy_translator import CopyTranslator
from whatsapp_ai.localization.customer_copy import Copy, localized
from whatsapp_ai.localization.fixed_text_translations import FixedTextTranslations
from whatsapp_ai.models.domain import Language
from whatsapp_ai.models.requests import IncomingMessageRequest
from whatsapp_ai.models.responses import MessageResponse
from whatsapp_ai.models.studio import StudioPolicy
from whatsapp_ai.orchestration.conversation_graph import ConversationGraph
from whatsapp_ai.orchestration.llm_limits import LlmLimits
from whatsapp_ai.orchestration.orchestrator import Orchestrator, OrchestratorSettings
from whatsapp_ai.orchestration.turn_context import FeatureFlags
from whatsapp_ai.storage.sql_store import SqlConversationStore, StoreTimings

ALL_WRITES_ENABLED = FeatureFlags(
    booking_writes=True, cancellation_writes=True, credit_checkout=True
)


class OrchestratorHarness:
    """The real Orchestrator over SQLite, with fake LLM, business tools and studio config.

    `now` is the clock the orchestrator reads, so tests move time by setting it. Call
    `await start()` before sending messages.
    """

    def __init__(
        self,
        tmp_path: Path,
        policy: StudioPolicy | None = None,
        tools: FakeBusinessTools | None = None,
        flags: FeatureFlags = ALL_WRITES_ENABLED,
        decision_timeout_seconds: float = 5,
        llm_limits: LlmLimits | None = None,
        business_tools_configured: bool = True,
        studio_config_cache_seconds: float | None = None,
    ) -> None:
        self.now: datetime = NOW
        self.llm = FakeLLMClient()
        self.tools = tools if tools is not None else FakeBusinessTools()
        self.studio_config = FakeStudioConfig({"studio_101": policy or build_policy()})
        # Seconds on the studio config cache's clock; tests move it to age cached policies.
        self.cache_clock = 0.0
        # The production cache in front of the fake, when a test needs its behaviour.
        studio_config: StudioConfigProvider = self.studio_config
        if studio_config_cache_seconds is not None:
            studio_config = CachedStudioConfigProvider(
                self.studio_config,
                studio_config_cache_seconds,
                monotonic_clock=lambda: self.cache_clock,
            )
        self.store = SqlConversationStore(
            SqliteDatabase(str(tmp_path / "orchestrator.db")),
            StoreTimings(
                workflow_session_ttl=timedelta(hours=24),
                message_dedup_retention=timedelta(days=7),
                processing_lease=timedelta(seconds=30),
            ),
        )
        self.orchestrator = Orchestrator(
            store=self.store,
            studio_config=studio_config,
            conversation_graph=ConversationGraph(
                IntentClassifier(self.llm),
                GroundedReplyGenerator(self.llm),
                FixedTextTranslations(CopyTranslator(self.llm), self.store),
            ),
            business_tools=self.tools if business_tools_configured else None,
            settings=OrchestratorSettings(
                decision_timeout_seconds=decision_timeout_seconds,
                lease_wait_seconds=0.3,
                workflow_session_ttl=timedelta(hours=24),
                booking_horizon_days=30,
                flags=flags,
                llm_limits=llm_limits or LlmLimits(),
            ),
            clock=lambda: self.now,
        )
        self._message_numbers = itertools.count(1)

    async def start(self) -> "OrchestratorHarness":
        """Create the tables and return the harness."""
        await self.store.create_schema()
        return self

    def build_request(
        self,
        text: str,
        *,
        message_id: str | None = None,
        history: list[dict[str, Any]] | None = None,
        verified: bool = True,
        channel: str = "whatsapp",
        conversation_id: str = "conv_8f3a2c",
        **policy_context: Any,
    ) -> IncomingMessageRequest:
        """Build a gateway request for `text` at `now`, with a fresh message_id.

        `verified=False` sends an unverified sender without a Rezerv customer ID; extra
        keywords update policy_context.
        """
        payload = build_request_payload(text=text)
        payload["message_id"] = message_id or f"wamid.{next(self._message_numbers)}"
        payload["channel"] = channel
        payload["conversation_id"] = conversation_id
        payload["recent_messages"] = history or []
        payload["received_at"] = self.now.isoformat()
        if not verified:
            payload["customer"] = {"external_id": "wa_anon", "customer_verified": False}
        payload["policy_context"].update(policy_context)
        return IncomingMessageRequest.model_validate(payload)

    async def send(self, text: str, **options: Any) -> MessageResponse:
        """Process `text` through the orchestrator and return its response."""
        return await self.orchestrator.process(self.build_request(text, **options))


# --- Shared expectations and helpers for orchestration tests ---------------------------


def english(key: Copy, **values: str) -> str:
    """The approved English text for `key`, so tests follow customer_copy.yaml wording."""
    return localized(key, Language.ENGLISH, **values)


STAFF_LINE = english(Copy.STAFF_INSTRUCTION)
DISCLOSURE = english(Copy.DISCLOSURE, studio="Test Studio")
# A session that starts with a greeting gets this instead of the disclosure.
WELCOME = english(Copy.WELCOME_LINE, studio="Test Studio") + "\n\n" + english(Copy.WELCOME)
HANDOFF = english(Copy.HANDOFF)
CHOICE_NOT_UNDERSTOOD = english(Copy.CHOICE_NOT_UNDERSTOOD)
CHOICES_EXPIRED = english(Copy.CHOICES_EXPIRED)
HANDOFF_WAITING = english(Copy.HANDOFF_WAITING)


def numbered_lines(text: str) -> list[str]:
    """The "1. ..." option lines of a numbered menu."""
    return [line for line in text.splitlines() if line[:1].isdigit() and ". " in line]


def history_with_recent_ai_reply(harness: OrchestratorHarness) -> list[dict[str, Any]]:
    """History with one AI reply a minute ago, so the disclosure is not repeated."""
    sent_at = (harness.now - timedelta(minutes=1)).isoformat()
    return [{"role": "ai", "text": "Earlier reply", "sent_at": sent_at}]
