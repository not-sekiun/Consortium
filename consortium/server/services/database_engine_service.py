from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine


@dataclass(frozen=True)
class DatabaseEngineService:
    database_engine: AsyncEngine
