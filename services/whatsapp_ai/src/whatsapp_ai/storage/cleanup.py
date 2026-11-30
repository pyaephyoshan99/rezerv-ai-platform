"""Scheduled deletion of expired rows and outdated translations (FR-25).

Expired rows are workflow states, message claims, leases and LLM usage counters.

Expiry is enforced by deleting rows, not only by ignoring them on read. Every replica
runs this loop; the deletes are idempotent, so overlapping runs are harmless.
"""

import asyncio
import dataclasses
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from rezerv_common.structured_logging import log_fields
from whatsapp_ai.storage.conversation_store import CleanupResult, ConversationStore

logger = logging.getLogger(__name__)

# During a rolling deploy, replicas still on the old English text save translations for
# it again. Only rows older than this are deleted, so the two versions do not fight.
OUTDATED_TRANSLATION_GRACE = timedelta(days=1)


async def run_cleanup_once(
    store: ConversationStore, now: datetime, translation_version: str
) -> CleanupResult:
    """Delete expired rows once and log the counts when anything was deleted.

    Args:
        store: The conversation store.
        now: The current time.
        translation_version: The current English text version (SOURCE_VERSION);
            unreviewed translations of other versions are deleted after the grace period.
    """
    result = await store.delete_expired(now)
    deleted_translations = await store.delete_outdated_translations(
        translation_version, now - OUTDATED_TRANSLATION_GRACE
    )
    result = dataclasses.replace(result, deleted_translations=deleted_translations)
    if any(dataclasses.astuple(result)):
        logger.info(
            "expired_rows_deleted",
            extra=log_fields(
                states=result.deleted_states,
                claims=result.deleted_claims,
                leases=result.deleted_leases,
                translations=result.deleted_translations,
                usage_counters=result.deleted_usage_counters,
            ),
        )
    return result


async def run_cleanup_loop(
    store: ConversationStore,
    interval_seconds: float,
    clock: Callable[[], datetime],
    translation_version: str,
) -> None:
    """Run until cancelled. A failed run is logged and retried at the next interval."""
    while True:
        try:
            await run_cleanup_once(store, clock(), translation_version)
        except Exception:
            logger.exception("expired_rows_cleanup_failed")
        await asyncio.sleep(interval_seconds)
