from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import AsyncAdaptedQueuePool

from consortium.server.database.database_models import Base

_IN_MEMORY_SQLITE_URL = "sqlite+aiosqlite:///:memory:"


async def create_in_memory_test_engine(create_tables: bool = True) -> AsyncEngine:
    engine = create_async_engine(
        _IN_MEMORY_SQLITE_URL,
        poolclass=AsyncAdaptedQueuePool,
        pool_size=1,
        max_overflow=0,
        connect_args={"check_same_thread": False},
    )
    if create_tables:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    return engine
