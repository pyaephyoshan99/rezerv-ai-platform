"""The conversation store interface the orchestrator depends on, and its result types.

The store holds message claims (deduplication), conversation leases (ordering across
replicas), short-lived workflow state and LLM usage counters for rate limits. It never
holds the customer's message text; a completed claim keeps the AI's own response, so a
retried message gets the identical answer. It also keeps the machine-translated fixed
text (TranslationStore), which holds no customer data. The shared SQL implementation
lives in sql_store.py.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from whatsapp_ai.models.domain import (
    ConversationKey,
    ConversationState,
    MessageKey,
    StoredConversationState,
)
from whatsapp_ai.models.responses import MessageResponse


class ClaimStatus(StrEnum):
    """Outcome of claiming a message, which decides whether this request processes it."""

    CLAIMED = "claimed"  # This request now owns the message.
    COMPLETED = "completed"  # Already processed; replay the stored response.
    IN_PROGRESS = "in_progress"  # Another request is processing it right now.
    # The message_id is already used in another conversation; it must not be processed
    # or answered from the other conversation's stored response.
    OTHER_CONVERSATION = "other_conversation"


@dataclass(frozen=True)
class MessageClaim:
    """Result of `claim_message`.

    `claim_token` is set only for CLAIMED and must be passed back to complete or release
    the claim. `stored_response` is set only for COMPLETED and is the response to replay.
    """

    status: ClaimStatus
    claim_token: str | None = None
    stored_response: MessageResponse | None = None


@dataclass(frozen=True)
class CleanupResult:
    """Number of rows deleted in one cleanup run, per kind."""

    deleted_states: int
    deleted_claims: int
    deleted_leases: int
    deleted_translations: int = 0
    deleted_usage_counters: int = 0


@dataclass(frozen=True)
class LlmUsageCounts:
    """LLM usage so far, read before a message may call the LLM.

    Attributes:
        conversation_messages_this_minute: Messages in this conversation that called the
            LLM in the current clock minute (UTC).
        conversation_messages_this_hour: The same for the current clock hour (UTC).
        conversation_messages_today: The same for the given studio-local day.
        studio_cost_micro_usd_today: Estimated LLM cost of the whole studio on the given
            studio-local day, in micro-dollars.
    """

    conversation_messages_this_minute: int
    conversation_messages_this_hour: int
    conversation_messages_today: int
    studio_cost_micro_usd_today: int


@dataclass(frozen=True)
class StoredTranslation:
    """A saved fixed-text translation (see fixed_text_translations.py)."""

    translation_json: str
    review_status: str  # "machine", or "reviewed" once a person has checked it.


class ConcurrentModificationError(Exception):
    """The workflow state changed since it was loaded, or the message claim was lost."""


class TranslationStore(Protocol):
    """Machine-translated fixed text, shared by all replicas and kept across restarts."""

    async def load_fixed_text_translation(
        self, language: str, source_version: str
    ) -> StoredTranslation | None:
        """Return the saved translation for a language and English text version, or None."""
        ...

    async def save_fixed_text_translation(
        self, language: str, source_version: str, translation_json: str, now: datetime
    ) -> None:
        """Save unless a translation for this language and version already exists."""
        ...

    async def delete_outdated_translations(
        self, current_source_version: str, created_before: datetime
    ) -> int:
        """Delete machine translations of older English text; return how many were deleted.

        Rows made for `current_source_version`, rows a person has reviewed, and rows
        created at or after `created_before` are kept.
        """
        ...


class ConversationStore(TranslationStore, Protocol):
    """Persistence the orchestrator needs for one message.

    Message claims, conversation leases, workflow state and the LLM usage counters.

    Implemented by `SqlConversationStore` for PostgreSQL and SQLite. All times are passed
    in by the caller so expiry is decided by the caller's clock.
    """

    async def claim_message(
        self, key: MessageKey, conversation_id: str, now: datetime
    ) -> MessageClaim:
        """Atomically claim a message before any other work (FR-01 step 2)."""
        ...

    async def release_failed_claim(self, key: MessageKey, claim_token: str) -> None:
        """Mark a claim failed so the same message_id can be retried."""
        ...

    async def acquire_conversation_lease(
        self, key: ConversationKey, holder_id: str, now: datetime
    ) -> bool:
        """Try to take the conversation's processing lease; return whether it was taken.

        Fails while another holder's unexpired lease exists, so messages in one
        conversation are processed one at a time across replicas.
        """
        ...

    async def release_conversation_lease(self, key: ConversationKey, holder_id: str) -> None:
        """Release the lease if `holder_id` still holds it; otherwise do nothing."""
        ...

    async def load_state(
        self, key: ConversationKey, now: datetime
    ) -> StoredConversationState | None:
        """Return unexpired workflow state, or None for a new or expired conversation."""
        ...

    async def save_state_and_complete(
        self,
        conversation_key: ConversationKey,
        state: ConversationState,
        expected_revision: int | None,
        message_key: MessageKey,
        claim_token: str,
        response: MessageResponse,
        now: datetime,
    ) -> None:
        """Persist the new state and the completed outcome in one transaction (step 12)."""
        ...

    async def load_llm_usage(
        self, key: ConversationKey, studio_day: str, now: datetime
    ) -> LlmUsageCounts:
        """Return the conversation's LLM messages this minute, hour and day, and the studio's cost.

        Args:
            key: The conversation.
            studio_day: The studio-local date (YYYY-MM-DD) the daily count and cost belong to.
            now: The current time; minute and hour windows are clock windows in UTC.
        """
        ...

    async def record_llm_usage(
        self, key: ConversationKey, studio_day: str, cost_micro_usd: int, now: datetime
    ) -> None:
        """Count one message that called the LLM and add its cost to the studio's day."""
        ...

    async def delete_conversation(self, key: ConversationKey) -> None:
        """Delete all stored data for one conversation (FR-25 deletion request)."""
        ...

    async def delete_expired(self, now: datetime) -> CleanupResult:
        """Delete expired states, claims, leases and usage counters; return the counts."""
        ...

    async def ping(self) -> bool:
        """Return whether the database answers; used by the readiness probe."""
        ...

    async def close(self) -> None:
        """Release the database connection or pool."""
        ...
