import asyncio
import asyncpg
from db_config import get_asyncpg_dsn


async def list_users():
    conn = await asyncpg.connect(dsn=get_asyncpg_dsn(), ssl="require")
    try:
        rows = await conn.fetch("SELECT id, email, full_name, is_active, created_at FROM users")
        for row in rows:
            print(f"Email: {row['email']} | Name: {row['full_name']} | Active: {row['is_active']}")
        if not rows:
            print("No users found.")
    finally:
        await conn.close()


asyncio.run(list_users())
