r"""The store fixtures: every store test runs on SQLite and on PostgreSQL.

PostgreSQL runs when TEST_DATABASE_URL is set (for example in CI), otherwise it is
skipped with a visible reason:

    docker run -d --rm -p 55432:5432 -e POSTGRES_USER=orchestrator \
        -e POSTGRES_PASSWORD=orchestrator -e POSTGRES_DB=orchestrator_test postgres:16-alpine
    TEST_DATABASE_URL=postgresql://orchestrator:orchestrator@localhost:55432/orchestrator_test
"""

import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from rezerv_common.sql import PostgresDatabase, SqliteDatabase
from services.whatsapp_ai.tests.storage.helpers import TIMINGS
from whatsapp_ai.storage.sql_store import SqlConversationStore


@pytest.fixture(params=["sqlite", "postgres"])
async def empty_store(
    request: pytest.FixtureRequest, tmp_path: Path
) -> AsyncIterator[SqlConversationStore]:
    """A store over a database that has no tables yet."""
    if request.param == "sqlite":
        database = SqliteDatabase(str(tmp_path / "store.db"))
    else:
        database_url = os.environ.get("TEST_DATABASE_URL")
        if not database_url:
            pytest.skip("TEST_DATABASE_URL is not set")
        database = PostgresDatabase(database_url, max_pool_size=5)
        await database.open()
        async with database.transaction() as transaction:
            for table in (
                "conversation_states",
                "message_claims",
                "conversation_leases",
                "fixed_text_translations",
                "conversation_llm_windows",
                "studio_llm_spend",
                "schema_migrations",
            ):
                await transaction.execute(f"DROP TABLE IF EXISTS {table}")
    conversation_store = SqlConversationStore(database, TIMINGS)
    yield conversation_store
    await conversation_store.close()


@pytest.fixture
async def store(empty_store: SqlConversationStore) -> SqlConversationStore:
    """The store with its schema created."""
    await empty_store.create_schema()
    return empty_store
