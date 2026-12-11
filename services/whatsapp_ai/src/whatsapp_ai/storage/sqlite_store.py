"""SQLite conversation store (local development and tests only).

Settings validation rejects SQLite in staging and production: it cannot share state
across replicas. The adapter itself is shared (rezerv_common.sql).
"""

from rezerv_common.sql import SqliteDatabase, sqlite_path_from_url
from whatsapp_ai.storage.sql_store import SqlConversationStore, StoreTimings


async def open_sqlite_store(database_url: str, timings: StoreTimings) -> SqlConversationStore:
    """Open the SQLite file from the URL, migrate its schema and return the store."""
    store = SqlConversationStore(SqliteDatabase(sqlite_path_from_url(database_url)), timings)
    await store.create_schema()
    return store
