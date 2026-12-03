"""Create the sample client record. User accounts must be provisioned separately."""
import asyncio
import uuid
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession
from sqlalchemy.orm import sessionmaker
from db_config import get_database_url

engine = create_async_engine(get_database_url())
AsyncSessionLocal = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def seed():
    async with AsyncSessionLocal() as db:
        result = await db.execute(text("SELECT id FROM clients WHERE name = 'ABC Trading LLC'"))
        existing = result.fetchone()
        if not existing:
            client_id = str(uuid.uuid4())
            await db.execute(text("""
                INSERT INTO clients (id, name, trn, email, is_active, created_at, updated_at)
                VALUES (:id, :name, :trn, :email, true, NOW(), NOW())
            """), {
                "id": client_id,
                "name": "ABC Trading LLC",
                "trn": "100234567890123",
                "email": "accounts@abctrading.ae",
            })
            print(f"Created sample client with id {client_id}.")
        else:
            print("Sample client already exists.")
        await db.commit()
    await engine.dispose()


asyncio.run(seed())
