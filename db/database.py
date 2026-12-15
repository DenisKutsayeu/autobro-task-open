from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from config import Config

engine = create_async_engine(
    Config.ASYNC_DATABASE_URI,
    pool_size=Config.DB_POOL_SIZE,          # базовый пул
    max_overflow=Config.DB_MAX_OVERFLOW,    # сколько можно временно сверх pool_size
    pool_timeout=Config.DB_POOL_TIMEOUT,    # сколько секунд ждать коннект из пула
    pool_recycle=Config.DB_POOL_RECYCLE,    # перераздача коннектов, помогает с долгоживущими
    pool_pre_ping=True,    # проверка "живой ли" коннект
    echo=False,
    hide_parameters=True,
    future=True,
)
AsyncSessionLocal = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False,
)

async def get_db() -> AsyncSession:
    async with AsyncSessionLocal() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
