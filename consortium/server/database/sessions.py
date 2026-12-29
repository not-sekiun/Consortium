from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Protocol

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from consortium.server.database.engine import SQLITE_WRITE_TRANSACTION_OPTION
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)


class SessionFactory(Protocol):
    """What a database needs from its session source.

    Matched by `async_sessionmaker` and by the database service's session factory
    handle, which is bound to the engine only while the database service is started.
    """

    def __call__(self) -> AsyncSession: ...

    def begin(self) -> AbstractAsyncContextManager[AsyncSession]: ...


class BaseDatabase:
    """Base for the persistence layers that sit on the server's database."""

    def __init__(self, session_factory: SessionFactory) -> None:
        self._session_factory = session_factory

    # Opens one transaction that commits on success and rolls back on error.
    #
    # Pass `write=True` for write transactions so SQLite acquires its write lock up
    # front via `BEGIN IMMEDIATE` (preventing SELECT-then-write TOCTOU races and
    # `SQLITE_BUSY_SNAPSHOT` errors while honoring `busy_timeout`). On PostgreSQL,
    # `write=True` is a no-op and row locking is controlled by `with_for_update()`.
    #
    # `StaleDataError` passes through untouched: it means the row was deleted
    # concurrently, which callers report as not found rather than as a database failure.
    # Every other SQLAlchemy error, and a failure to connect, is raised as a
    # `BaseDatabaseError` naming `action`, or as a `DatabaseIntegrityError` for a violated
    # constraint.
    @asynccontextmanager
    async def _session(
        self, action: str, *, write: bool = False
    ) -> AsyncGenerator[AsyncSession]:
        try:
            async with self._session_factory.begin() as session:
                if write:
                    await session.connection(
                        execution_options={SQLITE_WRITE_TRANSACTION_OPTION: True}
                    )
                yield session
        except StaleDataError:
            raise
        except IntegrityError as exc:
            raise DatabaseIntegrityError(
                message=f"Failed to {action}. A database constraint was violated."
            ) from exc
        # SQLAlchemy does not wrap the OSError of a server that cannot be reached.
        except (SQLAlchemyError, OSError) as exc:
            raise BaseDatabaseError(message=f"Failed to {action}.") from exc
