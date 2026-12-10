"""PostgreSQL conversation store (staging and production).

State is shared across replicas through this database. Each store operation is one
short transaction; no transaction is ever held open across LLM or MCP calls. The adapter
itself is shared (rezerv_common.sql).
"""

from rezerv_common.sql import PostgresDatabase
from whatsapp_ai.storage.sql_store import SqlConversationStore, StoreTimings


async def open_postgres_store(
    database_url: str, timings: StoreTimings, max_pool_size: int
) -> SqlConversationStore:
    """Create the PostgreSQL-backed store and start opening its connection pool.

    The schema is migrated on first use (`SqlConversationStore.ensure_schema`), not here, so an
    unreachable database does not stop startup.
    """
    database = PostgresDatabase(database_url, max_pool_size)
    await database.open()
    return SqlConversationStore(database, timings)
