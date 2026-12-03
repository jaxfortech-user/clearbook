"""Destructive maintenance tool: deletes every document and attached voucher."""
import asyncio
import os
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from db_config import get_database_url

engine = create_async_engine(get_database_url())


async def run():
    if os.environ.get("CLEARBOOK_CONFIRM_DELETE_ALL_DOCUMENTS") != "YES":
        raise RuntimeError("Set CLEARBOOK_CONFIRM_DELETE_ALL_DOCUMENTS=YES to delete every document and linked voucher.")
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM vouchers WHERE document_id IN (SELECT id FROM documents)"))
        result = await conn.execute(text("DELETE FROM documents RETURNING id"))
        print(f"Deleted {len(result.fetchall())} documents and their linked vouchers.")
    await engine.dispose()


asyncio.run(run())
