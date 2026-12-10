"""Versioned schema migrations for the conversation store (PostgreSQL and SQLite).

Each migration is applied once and recorded in `schema_migrations`. On first use the
store applies every migration the database has not recorded yet, in version order, in one
transaction under the schema lock (a PostgreSQL advisory lock), so replicas that start
together never apply one twice, and a failed migration leaves the schema unchanged.

To change the schema, append a `Migration` with the next version. Never edit or remove one
that has been released: databases that already applied it will not run it again.

Rules for a new migration:
- Additive first. Old replicas keep running during a rolling deploy, and a rollback runs
  old code on the new schema. Add a column as nullable or with a default; drop or rename
  only in a later release, once no running code reads the old shape.
- Use statements both PostgreSQL and SQLite accept (`ALTER TABLE ... ADD COLUMN`,
  `CREATE INDEX`, `CREATE TABLE`), or add the store test that proves the statement on both.
- Do not use IF NOT EXISTS to paper over a missing migration. Only migration 1 uses it,
  so databases created before migrations existed adopt it without error.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from rezerv_common.sql import SqlDatabase, SqlTransaction
from rezerv_common.structured_logging import log_fields
from whatsapp_ai.storage import sql_statements as sql

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Migration:
    """One schema change, applied once.

    Attributes:
        version: Its position; versions start at 1 and have no gaps.
        name: A short description, stored with the version for operators.
        statements: The SQL to run, in order, in the migration transaction.
    """

    version: int
    name: str
    statements: tuple[str, ...]


MIGRATIONS: tuple[Migration, ...] = (Migration(1, "initial_tables", sql.INITIAL_SCHEMA_STATEMENTS),)

_CREATE_MIGRATIONS_TABLE = """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version BIGINT PRIMARY KEY,
        name TEXT NOT NULL,
        applied_at DOUBLE PRECISION NOT NULL
    )
"""
_READ_APPLIED_VERSIONS = "SELECT version FROM schema_migrations"
_RECORD_MIGRATION = """
    INSERT INTO schema_migrations (version, name, applied_at)
    VALUES (%(version)s, %(name)s, %(applied_at)s)
"""


async def apply_migrations(
    database: SqlDatabase, migrations: Sequence[Migration] = MIGRATIONS
) -> list[int]:
    """Apply every migration the database has not recorded, in one transaction.

    A database that recorded versions this code does not know (it was migrated by a newer
    release, and this one is a rollback) is used as it is, with a warning: migrations are
    additive, so older code still works on the newer schema.

    Args:
        database: The database to migrate.
        migrations: The migrations to apply; the service's own by default.

    Returns:
        The versions applied by this call, in order; empty when the schema was current.

    Raises:
        ValueError: The migrations are not numbered 1, 2, 3 ... without gaps.
    """
    check_migration_order(migrations)
    async with database.transaction() as transaction:
        if database.schema_lock_statement:
            await transaction.execute(database.schema_lock_statement)
        await transaction.execute(_CREATE_MIGRATIONS_TABLE)
        applied = {int(row[0]) for row in await transaction.execute(_READ_APPLIED_VERSIONS)}
        newer = sorted(applied - {migration.version for migration in migrations})
        if newer:
            logger.warning(
                "schema_newer_than_code",
                extra=log_fields(unknown_versions=",".join(map(str, newer))),
            )
        pending = [migration for migration in migrations if migration.version not in applied]
        for migration in pending:
            await _apply(transaction, migration)
    for migration in pending:
        logger.info(
            "schema_migration_applied",
            extra=log_fields(version=migration.version, name=migration.name),
        )
    return [migration.version for migration in pending]


async def _apply(transaction: SqlTransaction, migration: Migration) -> None:
    """Run one migration's statements and record it as applied."""
    for statement in migration.statements:
        await transaction.execute(statement)
    await transaction.execute(
        _RECORD_MIGRATION,
        {
            "version": migration.version,
            "name": migration.name,
            "applied_at": datetime.now(UTC).timestamp(),
        },
    )


def check_migration_order(migrations: Sequence[Migration]) -> None:
    """Raise ValueError unless the versions are 1, 2, 3 ... in order, without gaps."""
    versions = [migration.version for migration in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise ValueError(f"migration versions must be 1..n in order, got {versions}")
