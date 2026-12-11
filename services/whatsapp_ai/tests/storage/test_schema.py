"""Creating and migrating the store's schema: on first use, and safely more than once."""

import pytest

from services.whatsapp_ai.tests.storage.helpers import (
    CONVERSATION,
    MESSAGE,
    NOW,
)
from whatsapp_ai.storage.cleanup import run_cleanup_once
from whatsapp_ai.storage.conversation_store import (
    ClaimStatus,
)
from whatsapp_ai.storage.migrations import (
    MIGRATIONS,
    Migration,
    apply_migrations,
    check_migration_order,
)
from whatsapp_ai.storage.sql_statements import INITIAL_SCHEMA_STATEMENTS
from whatsapp_ai.storage.sql_store import SqlConversationStore

pytestmark = pytest.mark.anyio


async def test_cleanup_before_any_other_operation_creates_the_tables(
    empty_store: SqlConversationStore,
) -> None:
    """Regression: the cleanup job used to run before the tables existed."""
    result = await run_cleanup_once(empty_store, NOW, "v1")

    assert result.deleted_states == 0
    assert (await empty_store.claim_message(MESSAGE, "conv_1", NOW)).status is ClaimStatus.CLAIMED


async def test_first_message_before_readiness_creates_the_tables(
    empty_store: SqlConversationStore,
) -> None:
    assert await empty_store.load_state(CONVERSATION, NOW) is None
    assert await empty_store.ping()


async def test_schema_creation_is_idempotent(store: SqlConversationStore) -> None:
    await store.create_schema()
    assert await store.ping()


# --- Migrations ---------------------------------------------------------------------------


def test_migration_versions_are_numbered_without_gaps() -> None:
    check_migration_order(MIGRATIONS)
    with pytest.raises(ValueError):
        check_migration_order([*MIGRATIONS, Migration(len(MIGRATIONS) + 2, "gap", ())])


async def test_first_use_applies_every_migration_once(
    empty_store: SqlConversationStore,
) -> None:
    database = empty_store._database

    assert await apply_migrations(database) == [m.version for m in MIGRATIONS]
    assert await apply_migrations(database) == []
    assert await applied_versions(empty_store) == [m.version for m in MIGRATIONS]


async def test_a_new_migration_is_applied_to_a_migrated_database(
    store: SqlConversationStore,
) -> None:
    next_version = len(MIGRATIONS) + 1
    added_column = Migration(
        next_version,
        "add_test_column",
        ("ALTER TABLE conversation_leases ADD COLUMN test_note TEXT",),
    )

    assert await apply_migrations(store._database, [*MIGRATIONS, added_column]) == [next_version]

    async with store._database.transaction() as transaction:
        rows = await transaction.execute("SELECT test_note FROM conversation_leases")
    assert rows == []
    # The store still works on the changed schema.
    assert await store.acquire_conversation_lease(CONVERSATION, "holder", NOW)


async def test_a_failed_migration_changes_nothing(store: SqlConversationStore) -> None:
    next_version = len(MIGRATIONS) + 1
    broken = Migration(
        next_version,
        "broken",
        (
            "ALTER TABLE conversation_leases ADD COLUMN half_done TEXT",
            "THIS IS NOT SQL",
        ),
    )

    with pytest.raises(Exception):  # noqa: B017 - each driver raises its own error type
        await apply_migrations(store._database, [*MIGRATIONS, broken])

    assert await applied_versions(store) == [m.version for m in MIGRATIONS]
    # The column was rolled back with the rest, so adding it again succeeds.
    fixed = Migration(
        next_version, "fixed", ("ALTER TABLE conversation_leases ADD COLUMN half_done TEXT",)
    )
    assert await apply_migrations(store._database, [*MIGRATIONS, fixed]) == [next_version]


async def test_tables_made_before_migrations_existed_are_adopted(
    empty_store: SqlConversationStore,
) -> None:
    # A database created by the code before migrations: the tables, with data, and no
    # schema_migrations table.
    database = empty_store._database
    async with database.transaction() as transaction:
        for statement in INITIAL_SCHEMA_STATEMENTS:
            await transaction.execute(statement)
    empty_store._schema_ready = True
    assert (await empty_store.claim_message(MESSAGE, "conv_1", NOW)).status is ClaimStatus.CLAIMED

    assert await apply_migrations(database) == [m.version for m in MIGRATIONS]

    claim = await empty_store.claim_message(MESSAGE, "conv_1", NOW)
    assert claim.status is ClaimStatus.IN_PROGRESS  # The data is still there.


async def test_a_database_migrated_by_newer_code_is_used_as_it_is(
    store: SqlConversationStore, caplog: pytest.LogCaptureFixture
) -> None:
    newer = Migration(len(MIGRATIONS) + 1, "from_a_newer_release", ("SELECT 1",))
    await apply_migrations(store._database, [*MIGRATIONS, newer])

    assert await apply_migrations(store._database) == []
    assert "schema_newer_than_code" in caplog.text
    assert await store.ping()


async def applied_versions(store: SqlConversationStore) -> list[int]:
    """Return the versions recorded in schema_migrations, in order."""
    async with store._database.transaction() as transaction:
        rows = await transaction.execute("SELECT version FROM schema_migrations ORDER BY version")
    return [int(row[0]) for row in rows]
