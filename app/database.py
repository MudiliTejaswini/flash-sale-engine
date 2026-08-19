import os
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import declarative_base

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+asyncpg://flashsale:flashsale@localhost:5432/flashsale",
)

engine = engine = create_async_engine( DATABASE_URL, echo=False, pool_size=20, max_overflow=10, pool_pre_ping=True, pool_recycle=300,)
AsyncSessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

Base = declarative_base()


async def get_db():
    async with AsyncSessionLocal() as session:
        yield session
