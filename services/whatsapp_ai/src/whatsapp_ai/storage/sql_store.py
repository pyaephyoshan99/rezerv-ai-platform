"""ConversationStore implemented once in SQL, for PostgreSQL and SQLite.

`SqlConversationStore` runs the same statements and logic on both databases through the
shared `SqlDatabase` adapters (rezerv_common.sql).
"""

import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from rezerv_common.sql import SqlDatabase
from whatsapp_ai.models.domain import (
    ConversationKey,
    ConversationState,
    MessageKey,
    StoredConversationState,
)
from whatsapp_ai.models.responses import MessageResponse
from whatsapp_ai.storage import sql_statements as sql
from whatsapp_ai.storage.conversation_store import (
    ClaimStatus,
    CleanupResult,
    ConcurrentModificationError,
    LlmUsageCounts,
    MessageClaim,
    StoredTranslation,
)

_MINUTE_SECONDS = 60
_HOUR_SECONDS = 3600
# A studio-local day can end up to 14 hours after the UTC day; two days covers every zone.
_SPEND_RETENTION = timedelta(days=2)


@dataclass(frozen=True)
class StoreTimings:
    """How long stored rows and leases last, taken from settings."""

    workflow_session_ttl: timedelta
    message_dedup_retention: timedelta
    processing_lease: timedelta  # Message claim lease and conversation lease duration.


class SqlConversationStore:
    """The `ConversationStore` implementation, shared by PostgreSQL and SQLite.

    Each operation is one short transaction. Tables are created on first use. Timestamps are
    stored as UTC epoch seconds.
    """

    def __init__(self, database: SqlDatabase, timings: StoreTimings) -> None:
        self._database = database
        self._timings = timings
        self._schema_ready = False

    async def create_schema(self) -> None:
        """Create all tables and indexes if they do not exist.

        On PostgreSQL an advisory lock makes replicas that start together run this in turn.
        """
        async with self._database.transaction() as transaction:
            if self._database.schema_lock_statement:
                await transaction.execute(self._database.schema_lock_statement)
            for statement in sql.SCHEMA_STATEMENTS:
                await transaction.execute(statement)
        self._schema_ready = True

    async def ensure_schema(self) -> None:
        """Create the tables on first use, whichever operation comes first.

        A database that is unreachable at startup is retried on the next call, so the
        cleanup job, message handling and readiness never depend on startup order.
        """
        if not self._schema_ready:
            await self.create_schema()

    async def claim_message(
        self, key: MessageKey, conversation_id: str, now: datetime
    ) -> MessageClaim:
        """Claim a message for processing, or report that it is done or already in progress.

        A new claim is taken when the message was never seen, its earlier claim in the same
        conversation failed or its processing lease ran out, or its retention period has
        passed. A message_id still held by another conversation gives OTHER_CONVERSATION.
        """
        await self.ensure_schema()
        claim_token = uuid.uuid4().hex
        parameters = {
            **_message_parameters(key),
            "conversation_id": conversation_id,
            "claim_token": claim_token,
            "now": _epoch(now),
            "lease_expires_at": _epoch(now + self._timings.processing_lease),
            "expires_at": _epoch(now + self._timings.message_dedup_retention),
        }
        async with self._database.transaction() as transaction:
            if await transaction.execute(sql.CLAIM_MESSAGE, parameters):
                return MessageClaim(ClaimStatus.CLAIMED, claim_token=claim_token)
            rows = await transaction.execute(sql.READ_CLAIM, _message_parameters(key))

        status, response_json, claimed_conversation_id = rows[0]
        if claimed_conversation_id != conversation_id:
            return MessageClaim(ClaimStatus.OTHER_CONVERSATION)
        if status == "completed" and response_json:
            return MessageClaim(
                ClaimStatus.COMPLETED,
                stored_response=MessageResponse.model_validate_json(response_json),
            )
        return MessageClaim(ClaimStatus.IN_PROGRESS)

    async def release_failed_claim(self, key: MessageKey, claim_token: str) -> None:
        """Mark this claim failed so the same message can be claimed again.

        Does nothing if the claim token no longer matches or the claim is not in progress.
        """
        await self.ensure_schema()
        async with self._database.transaction() as transaction:
            await transaction.execute(
                sql.FAIL_CLAIM, {**_message_parameters(key), "claim_token": claim_token}
            )

    async def acquire_conversation_lease(
        self, key: ConversationKey, holder_id: str, now: datetime
    ) -> bool:
        """Take the conversation lease when it is free or expired; return whether it was taken."""
        await self.ensure_schema()
        parameters = {
            **_conversation_parameters(key),
            "holder_id": holder_id,
            "now": _epoch(now),
            "expires_at": _epoch(now + self._timings.processing_lease),
        }
        async with self._database.transaction() as transaction:
            return bool(await transaction.execute(sql.ACQUIRE_LEASE, parameters))

    async def release_conversation_lease(self, key: ConversationKey, holder_id: str) -> None:
        """Delete the conversation lease if `holder_id` still holds it."""
        await self.ensure_schema()
        async with self._database.transaction() as transaction:
            await transaction.execute(
                sql.RELEASE_LEASE, {**_conversation_parameters(key), "holder_id": holder_id}
            )

    async def load_state(
        self, key: ConversationKey, now: datetime
    ) -> StoredConversationState | None:
        """Return unexpired workflow state with its revision, or None."""
        await self.ensure_schema()
        async with self._database.transaction() as transaction:
            rows = await transaction.execute(
                sql.LOAD_STATE, {**_conversation_parameters(key), "now": _epoch(now)}
            )
        if not rows:
            return None
        state_json, revision = rows[0]
        return StoredConversationState(
            state=ConversationState.model_validate_json(state_json), revision=int(revision)
        )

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
        """Save the new workflow state and mark the message claim completed, atomically.

        With `expected_revision` None a new state row is inserted (an expired row may be
        replaced); otherwise the row is updated only if its revision still matches. The stored
        response is what later duplicates of this message receive.

        Raises:
            ConcurrentModificationError: The state was changed by another request, or this
                request no longer holds the message claim. Nothing is saved.
        """
        await self.ensure_schema()
        state_parameters = {
            **_conversation_parameters(conversation_key),
            "state_json": state.model_dump_json(),
            "now": _epoch(now),
            "expires_at": _epoch(now + self._timings.workflow_session_ttl),
            "expected_revision": expected_revision,
        }
        claim_parameters = {
            **_message_parameters(message_key),
            "claim_token": claim_token,
            "response_json": response.model_dump_json(),
            "now": _epoch(now),
        }
        state_statement = sql.INSERT_STATE if expected_revision is None else sql.UPDATE_STATE
        async with self._database.transaction() as transaction:
            if not await transaction.execute(state_statement, state_parameters):
                raise ConcurrentModificationError("workflow state changed")
            if not await transaction.execute(sql.COMPLETE_CLAIM, claim_parameters):
                raise ConcurrentModificationError("message claim was lost")

    async def load_llm_usage(
        self, key: ConversationKey, studio_day: str, now: datetime
    ) -> LlmUsageCounts:
        """Return this minute's, hour's and studio_day's LLM messages and the studio's cost."""
        await self.ensure_schema()
        window_parameters = {
            **_conversation_parameters(key),
            "minute_start": _window_start(now, _MINUTE_SECONDS),
            "hour_start": _window_start(now, _HOUR_SECONDS),
            "day_start": _day_start(studio_day),
        }
        spend_parameters = {"studio_id": key.studio_id, "spend_day": studio_day}
        async with self._database.transaction() as transaction:
            windows = await transaction.execute(
                sql.LOAD_CONVERSATION_LLM_WINDOWS, window_parameters
            )
            spend = await transaction.execute(sql.LOAD_STUDIO_LLM_SPEND, spend_parameters)
        counts = {window_name: int(message_count) for window_name, message_count in windows}
        return LlmUsageCounts(
            conversation_messages_this_minute=counts.get("minute", 0),
            conversation_messages_this_hour=counts.get("hour", 0),
            conversation_messages_today=counts.get("day", 0),
            studio_cost_micro_usd_today=int(spend[0][0]) if spend else 0,
        )

    async def record_llm_usage(
        self, key: ConversationKey, studio_day: str, cost_micro_usd: int, now: datetime
    ) -> None:
        """Count one LLM message in the minute, hour and day windows and add its cost to the day.

        Minute and hour rows expire when their window ends; the day row and daily spend
        rows are kept for _SPEND_RETENTION so the day is complete in every timezone.
        """
        await self.ensure_schema()
        day_start = _day_start(studio_day)
        windows = (
            ("minute", _window_start(now, _MINUTE_SECONDS), _MINUTE_SECONDS),
            ("hour", _window_start(now, _HOUR_SECONDS), _HOUR_SECONDS),
            ("day", day_start, _SPEND_RETENTION.total_seconds()),
        )
        async with self._database.transaction() as transaction:
            for window_name, window_start, lifetime_seconds in windows:
                await transaction.execute(
                    sql.COUNT_CONVERSATION_LLM_MESSAGE,
                    {
                        **_conversation_parameters(key),
                        "window_name": window_name,
                        "window_start": window_start,
                        "expires_at": window_start + lifetime_seconds,
                    },
                )
            await transaction.execute(
                sql.ADD_STUDIO_LLM_SPEND,
                {
                    "studio_id": key.studio_id,
                    "spend_day": studio_day,
                    "cost_micro_usd": cost_micro_usd,
                    "expires_at": _epoch(now + _SPEND_RETENTION),
                },
            )

    async def delete_conversation(self, key: ConversationKey) -> None:
        """Delete the conversation's state, claims, lease and usage counters in one transaction."""
        await self.ensure_schema()
        async with self._database.transaction() as transaction:
            for statement in sql.DELETE_CONVERSATION_STATEMENTS:
                await transaction.execute(statement, _conversation_parameters(key))

    async def delete_expired(self, now: datetime) -> CleanupResult:
        """Delete expired states, claims, leases and usage counters.

        Claims still being processed are kept.
        """
        await self.ensure_schema()
        parameters = {"now": _epoch(now)}
        async with self._database.transaction() as transaction:
            states = await transaction.execute(sql.DELETE_EXPIRED_STATES, parameters)
            claims = await transaction.execute(sql.DELETE_EXPIRED_CLAIMS, parameters)
            leases = await transaction.execute(sql.DELETE_EXPIRED_LEASES, parameters)
            usage_counters = [
                row
                for statement in sql.DELETE_EXPIRED_USAGE_COUNTERS
                for row in await transaction.execute(statement, parameters)
            ]
        return CleanupResult(
            len(states), len(claims), len(leases), deleted_usage_counters=len(usage_counters)
        )

    async def load_fixed_text_translation(
        self, language: str, source_version: str
    ) -> StoredTranslation | None:
        """Return the saved translation for a language and text version, or None."""
        await self.ensure_schema()
        parameters = {"language": language, "source_version": source_version}
        async with self._database.transaction() as transaction:
            rows = await transaction.execute(sql.LOAD_FIXED_TEXT_TRANSLATION, parameters)
        if not rows:
            return None
        translation_json, review_status = rows[0]
        return StoredTranslation(translation_json=translation_json, review_status=review_status)

    async def list_fixed_text_translations(self, source_version: str) -> list[tuple[str, str]]:
        """Return (language, review_status) of every translation of this English text version.

        Used by the translation review command; the message path never lists translations.
        """
        await self.ensure_schema()
        async with self._database.transaction() as transaction:
            rows = await transaction.execute(
                sql.LIST_FIXED_TEXT_TRANSLATIONS, {"source_version": source_version}
            )
        return [(language, review_status) for language, review_status in rows]

    async def save_reviewed_translation(
        self, language: str, source_version: str, translation_json: str, now: datetime
    ) -> None:
        """Save a person's reviewed translation, replacing the machine one if there is one."""
        await self.ensure_schema()
        async with self._database.transaction() as transaction:
            await transaction.execute(
                sql.SAVE_REVIEWED_TRANSLATION,
                {
                    "language": language,
                    "source_version": source_version,
                    "translation_json": translation_json,
                    "now": _epoch(now),
                },
            )

    async def delete_outdated_translations(
        self, current_source_version: str, created_before: datetime
    ) -> int:
        """Delete unreviewed translations of older English text created before a time."""
        await self.ensure_schema()
        parameters = {
            "source_version": current_source_version,
            "created_before": _epoch(created_before),
        }
        async with self._database.transaction() as transaction:
            rows = await transaction.execute(sql.DELETE_OUTDATED_TRANSLATIONS, parameters)
        return len(rows)

    async def save_fixed_text_translation(
        self, language: str, source_version: str, translation_json: str, now: datetime
    ) -> None:
        """Save a machine translation unless one already exists; the first save wins."""
        await self.ensure_schema()
        async with self._database.transaction() as transaction:
            await transaction.execute(
                sql.SAVE_FIXED_TEXT_TRANSLATION,
                {
                    "language": language,
                    "source_version": source_version,
                    "translation_json": translation_json,
                    "now": _epoch(now),
                },
            )

    async def ping(self) -> bool:
        """Run `SELECT 1`, creating the tables first if needed; return whether it answered."""
        await self.ensure_schema()
        async with self._database.transaction() as transaction:
            return bool(await transaction.execute("SELECT 1"))

    async def close(self) -> None:
        """Close the underlying database."""
        await self._database.close()


def _epoch(moment: datetime) -> float:
    """Convert a datetime to epoch seconds, the format every timestamp column uses."""
    return moment.timestamp()


def _day_start(studio_day: str) -> float:
    """Return a stable start value for a studio-local day: UTC midnight of that date.

    Only identifies the day's window; the day itself is decided by the caller (studio_day).
    """
    day = date.fromisoformat(studio_day)
    return float((day - date(1970, 1, 1)).days * 86_400)


def _window_start(moment: datetime, window_seconds: int) -> float:
    """Return the start of the UTC clock window (minute or hour) that `moment` falls in."""
    epoch = _epoch(moment)
    return float(epoch - epoch % window_seconds)


def _message_parameters(key: MessageKey) -> dict[str, str]:
    """Return the SQL parameters that identify one message claim row."""
    return {"studio_id": key.studio_id, "channel": key.channel.value, "message_id": key.message_id}


def _conversation_parameters(key: ConversationKey) -> dict[str, str]:
    """Return the SQL parameters that identify one conversation's rows."""
    return {
        "studio_id": key.studio_id,
        "channel": key.channel.value,
        "conversation_id": key.conversation_id,
    }
