"""Small SQL database adapters shared by the services: PostgreSQL and SQLite.

A service's store runs the same statements on either database through `SqlDatabase`:
one short transaction at a time, `%(name)s` parameters (translated for SQLite).
PostgreSQL is for staging and production (shared across replicas); SQLite is for local
development and tests only (one process, one connection).
"""

import asyncio
import re
import sqlite3
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Protocol

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool


class SqlTransaction(Protocol):
    """One open database transaction."""

    async def execute(
        self, statement: str, parameters: dict[str, Any] | None = None
    ) -> list[tuple]:
        """Run one statement; return its rows (empty when it returns none)."""
        ...


class SqlDatabase(Protocol):
    """The database adapter a store runs on (PostgreSQL or SQLite)."""

    # Serializes schema creation across replicas; None when not needed (SQLite).
    schema_lock_statement: str | None

    def transaction(self) -> AbstractAsyncContextManager[SqlTransaction]:
        """Open a transaction that commits on normal exit and rolls back on error."""
        ...

    async def close(self) -> None:
        """Close the database connection or pool."""
        ...


# --- PostgreSQL ---------------------------------------------------------------------------


class _PostgresTransaction:
    """Runs statements on one pooled connection inside an open transaction."""

    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def execute(
        self, statement: str, parameters: dict[str, Any] | None = None
    ) -> list[tuple]:
        """Run one statement; return its rows (empty when it returns none)."""
        cursor = await self._connection.execute(statement, parameters)
        if cursor.description is None:
            return []
        return await cursor.fetchall()


class PostgresDatabase:
    """`SqlDatabase` adapter backed by a psycopg connection pool."""

    # A transaction-scoped advisory lock: replicas starting together create tables in turn.
    schema_lock_statement = "SELECT pg_advisory_xact_lock(724100001)"

    def __init__(self, database_url: str, max_pool_size: int) -> None:
        # open=False: the pool is opened in the app lifespan. An unreachable database then
        # shows up as "not ready" instead of crashing startup.
        self._pool = AsyncConnectionPool(
            database_url, min_size=1, max_size=max_pool_size, open=False
        )

    async def open(self) -> None:
        """Start opening the pool in the background, without waiting for a connection."""
        await self._pool.open(wait=False)

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[_PostgresTransaction]:
        """Borrow a pooled connection and run one transaction on it.

        Commits when the block exits normally and rolls back when it raises.
        """
        async with self._pool.connection() as connection, connection.transaction():
            yield _PostgresTransaction(connection)

    async def close(self) -> None:
        """Close the pool and all its connections."""
        await self._pool.close()


# --- SQLite (local development and tests only) -------------------------------------------

_SQLITE_URL_PREFIX = "sqlite:///"
# Shared statements use psycopg's %(name)s style; sqlite3 expects :name.
_PSYCOPG_PARAMETER = re.compile(r"%\((\w+)\)s")


def sqlite_path_from_url(database_url: str) -> str:
    """Return the file path from a `sqlite:///path` URL.

    Raises:
        ValueError: The URL does not start with `sqlite:///`.
    """
    if not database_url.startswith(_SQLITE_URL_PREFIX):
        raise ValueError("SQLite URLs must look like sqlite:///path/to/file.db")
    return database_url.removeprefix(_SQLITE_URL_PREFIX)


class _SqliteTransaction:
    """Runs statements on the shared SQLite connection inside an open transaction."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    async def execute(
        self, statement: str, parameters: dict[str, Any] | None = None
    ) -> list[tuple]:
        """Run one statement in a worker thread; return its rows.

        Converts the shared `%(name)s` parameters to sqlite3's `:name` style first.
        """
        sqlite_statement = _PSYCOPG_PARAMETER.sub(r":\1", statement)
        return await asyncio.to_thread(self._run, sqlite_statement, parameters or {})

    def _run(self, statement: str, parameters: dict[str, Any]) -> list[tuple]:
        """Execute one statement on the connection and fetch all its rows (blocking)."""
        return self._connection.execute(statement, parameters).fetchall()


class SqliteDatabase:
    """`SqlDatabase` adapter over one SQLite connection, used by one process only.

    An asyncio lock lets only one transaction run at a time; blocking calls run in a
    worker thread so they never stall the event loop.
    """

    schema_lock_statement = None  # One process, one connection: nothing to serialize.

    def __init__(self, path: str) -> None:
        # isolation_level=None: transactions are opened explicitly below.
        self._connection = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[_SqliteTransaction]:
        """Run one `BEGIN IMMEDIATE` transaction; commit on success, roll back on error."""
        async with self._lock:
            await asyncio.to_thread(self._connection.execute, "BEGIN IMMEDIATE")
            try:
                yield _SqliteTransaction(self._connection)
            except BaseException:
                await asyncio.to_thread(self._connection.execute, "ROLLBACK")
                raise
            await asyncio.to_thread(self._connection.execute, "COMMIT")

    async def close(self) -> None:
        """Close the SQLite connection."""
        await asyncio.to_thread(self._connection.close)
