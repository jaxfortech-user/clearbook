import asyncio
import asyncpg
from db_config import get_asyncpg_dsn


async def check():
    try:
        conn = await asyncpg.connect(dsn=get_asyncpg_dsn(), ssl="require")
        rows = await conn.fetch("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
        print("Connected. Tables:", [r["table_name"] for r in rows])
        await conn.close()
    except Exception as exc:
        print("Database connection failed:", type(exc).__name__)


asyncio.run(check())
