import asyncio
import os
from pathlib import Path

from sqlalchemy.ext.asyncio import create_async_engine


async def main() -> None:
    database_url = os.getenv("MIGRATION_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError("MIGRATION_DATABASE_URL or DATABASE_URL must be set")

    grant_file = Path(__file__).with_name("grant-runtime-privileges.sql")
    statements = [
        statement.strip() for statement in grant_file.read_text(encoding="utf-8").split(";") if statement.strip()
    ]
    engine = create_async_engine(database_url, pool_pre_ping=True)
    try:
        async with engine.begin() as connection:
            for statement in statements:
                await connection.exec_driver_sql(statement)
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
