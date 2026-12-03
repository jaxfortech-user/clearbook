"""Reset one account password using one-time environment inputs."""
import asyncio
import os
import asyncpg
from passlib.context import CryptContext
from db_config import get_asyncpg_dsn

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")


async def reset():
    email = os.environ.get("CLEARBOOK_RESET_EMAIL", "").strip().lower()
    password = os.environ.get("CLEARBOOK_RESET_PASSWORD", "")
    if not email or len(password) < 12:
        raise RuntimeError("Set CLEARBOOK_RESET_EMAIL and a 12+ character CLEARBOOK_RESET_PASSWORD.")
    conn = await asyncpg.connect(dsn=get_asyncpg_dsn(), ssl="require")
    try:
        result = await conn.execute(
            "UPDATE users SET hashed_password = $1 WHERE email = $2",
            pwd_context.hash(password), email,
        )
        print(f"Password reset result for {email}: {result}")
    finally:
        await conn.close()


asyncio.run(reset())
