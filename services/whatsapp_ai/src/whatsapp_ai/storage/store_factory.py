"""Builds the conversation store that matches DATABASE_URL."""

from datetime import timedelta

from whatsapp_ai.config import Settings
from whatsapp_ai.storage.postgres_store import open_postgres_store
from whatsapp_ai.storage.sql_store import SqlConversationStore, StoreTimings
from whatsapp_ai.storage.sqlite_store import open_sqlite_store


def store_timings(settings: Settings) -> StoreTimings:
    """Convert the retention and lease settings, given in seconds, to `StoreTimings`."""
    return StoreTimings(
        workflow_session_ttl=timedelta(seconds=settings.workflow_session_ttl_seconds),
        message_dedup_retention=timedelta(seconds=settings.message_dedup_retention_seconds),
        processing_lease=timedelta(seconds=settings.message_claim_lease_seconds),
    )


async def open_conversation_store(settings: Settings) -> SqlConversationStore | None:
    """Return the configured store, or None when DATABASE_URL is not set."""
    if settings.database_url is None:
        return None
    database_url = settings.database_url.get_secret_value()
    timings = store_timings(settings)
    if database_url.startswith("sqlite:"):
        return await open_sqlite_store(database_url, timings)
    # PostgreSQL schema creation is retried by the readiness check, so an unreachable
    # database at startup leaves the service not ready instead of crashing it.
    return await open_postgres_store(database_url, timings, settings.database_pool_max_size)
