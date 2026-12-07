from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)


# `session_factory` provides the `async_sessionmaker` interface: called to open a
# session, and `.begin()` to open a transactional one.
@asynccontextmanager
async def read_only_session(
    session_factory: Any, action: str
) -> AsyncGenerator[AsyncSession]:
    try:
        async with session_factory() as session:
            yield session
    except SQLAlchemyError as exc:
        raise BaseDatabaseError(message=f"Failed to {action}.") from exc


# StaleDataError passes through untouched: it means the row was deleted concurrently,
# which callers report as not found rather than as a database failure.
@asynccontextmanager
async def transaction_session(
    session_factory: Any, action: str
) -> AsyncGenerator[AsyncSession]:
    try:
        async with session_factory.begin() as session:
            yield session
    except StaleDataError:
        raise
    except IntegrityError as exc:
        raise DatabaseIntegrityError(
            message=f"Failed to {action}. A database constraint was violated."
        ) from exc
    except SQLAlchemyError as exc:
        raise BaseDatabaseError(message=f"Failed to {action}.") from exc
