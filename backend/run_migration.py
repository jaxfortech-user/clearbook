"""Legacy one-off migration runner; use Alembic for new schema changes."""
import asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from db_config import get_database_url

engine = create_async_engine(get_database_url())

sql = """
ALTER TABLE vouchers
    ADD COLUMN IF NOT EXISTS currency VARCHAR(10) DEFAULT 'AED',
    ADD COLUMN IF NOT EXISTS approved_entries JSON,
    ADD COLUMN IF NOT EXISTS approved_by VARCHAR(255),
    ADD COLUMN IF NOT EXISTS approved_at TIMESTAMP,
    ADD COLUMN IF NOT EXISTS rejection_reason TEXT,
    ADD COLUMN IF NOT EXISTS tally_voucher_id VARCHAR(100),
    ADD COLUMN IF NOT EXISTS tally_company VARCHAR(255);
"""


async def run():
    async with engine.begin() as conn:
        await conn.execute(text(sql))
    print("Migration done.")
    await engine.dispose()


asyncio.run(run())
