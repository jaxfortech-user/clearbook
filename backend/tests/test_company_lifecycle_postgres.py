"""Archive, restore and erase, against a database built by the real migrations."""
import os
import subprocess
import sys
import unittest
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import MetaData, func, insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.models.accounting_work import AccountingJob
from app.models.client import Client
from app.models.company_erasure import CompanyErasure
from app.models.document import Document
from app.models.user import User
from app.models.voucher import Voucher
from app.services import company_lifecycle as life

URL = os.getenv("CLEARBOOK_TEST_POSTGRES_URL")
KEPT = {"users", "tenants", "alembic_version", "validation_changes"}  # validation_changes: work notes left by delete triggers


class Bucket:
    """Versioned storage. `purge` is the permission to remove earlier versions, given for one folder only."""
    def __init__(self, *keys, purge="", down=False):
        self.live, self.old, self.purge, self.down = set(keys), set(keys), purge, down

    def delete_objects(self, Bucket, Delete):
        if self.down:
            raise ConnectionError("offline")
        done = []
        for item in Delete["Objects"]:
            if "VersionId" in item:
                assert self.purge and item["Key"].startswith(self.purge), item
                self.old.discard(item["Key"])
            else:
                self.live.discard(item["Key"])
                done.append(dict(Key=item["Key"], DeleteMarker=True))
        return dict(Deleted=done)

    def get_paginator(self, name):
        return self

    def paginate(self, Bucket, Prefix):
        if not self.purge or not Prefix.startswith(self.purge):
            raise PermissionError("AccessDenied")
        return [dict(Versions=[dict(Key=k, VersionId="1") for k in sorted(self.old) if k.startswith(Prefix)])]


@unittest.skipUnless(URL, "Requires an explicitly configured isolated PostgreSQL test database")
class CompanyLifecycle(unittest.IsolatedAsyncioTestCase):
    async def admin(self, statement):
        engine = create_async_engine(URL, isolation_level="AUTOCOMMIT")
        async with engine.connect() as connection:
            await connection.execute(text(statement))
        await engine.dispose()

    async def asyncSetUp(self):
        self.name = "clearbook_lifecycle_" + uuid.uuid4().hex
        await self.admin(f'CREATE DATABASE "{self.name}"')
        url = make_url(URL).set(database=self.name).render_as_string(hide_password=False)
        run = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=Path(__file__).parents[1],
                             env={**os.environ, "DATABASE_URL": url}, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr[-800:])
        self.engine = create_async_engine(url)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.meta = MetaData()
        async with self.engine.connect() as connection:
            await connection.run_sync(lambda sync: self.meta.reflect(bind=sync))

    async def asyncTearDown(self):
        await self.engine.dispose()
        assert self.name.startswith("clearbook_lifecycle_")
        await self.admin(f'DROP DATABASE "{self.name}" WITH (FORCE)')

    async def fill(self, tenant, company, **client):
        """One row in every table of the live schema, so a table nobody thought of is tested too."""
        ids = {("clients", "id"): company, ("tenants", "id"): tenant}
        def value(table, column):
            kind = str(column.type).upper()
            if getattr(column.type, "enums", None): return column.type.enums[0]
            if "[]" in kind: return []
            if "JSON" in kind: return {}
            if "BOOL" in kind: return False
            if any(k in kind for k in ("INT", "NUMERIC", "FLOAT", "DOUBLE", "REAL")): return 1
            if "TIMESTAMP" in kind: return datetime(2026, 4, 1, tzinfo=timezone.utc if column.type.timezone else None)
            if kind == "DATE": return date(2026, 4, 1)
            return (company + column.name)[:getattr(column.type, "length", None) or 60]
        async with self.engine.begin() as db:
            for table in reversed(life.delete_order(self.meta)):
                if table.name in ("alembic_version", "company_erasures", "validation_changes") or table.name.startswith(("firm_", "signup_")):
                    continue
                if table.name in ("tenants", "users") and (await db.execute(select(func.count()).select_from(table).where(
                        table.c.id.in_([tenant, tenant + "-ca"])))).scalar_one():
                    ids[(table.name, "id")] = tenant if table.name == "tenants" else tenant + "-ca"
                    continue
                row = {}
                for column in table.c:
                    parent = next(iter(column.foreign_keys), None)
                    if (table.name, column.name) in ids: row[column.name] = ids[(table.name, column.name)]
                    elif table.name == "users" and column.name in ("id", "email", "role"):
                        row[column.name] = dict(id=tenant + "-ca", email=tenant + "@x.test", role="ca_admin")[column.name]
                    elif column.name == "tenant_id": row[column.name] = tenant
                    elif parent is not None and parent.column.table.name != table.name:
                        row[column.name] = ids.get((parent.column.table.name, parent.column.name))
                    elif column.name == "client_id": row[column.name] = company
                    elif column.name == "s3_key": row[column.name] = f"documents/test/{tenant}/{company}/a.pdf"
                    elif table.name == "clients" and column.name in client: row[column.name] = client[column.name]
                    elif table.name == "clients" and column.name == "name": row[column.name] = "Juniper Test LLC"
                    elif table.name == "clients" and column.name == "is_active": row[column.name] = True
                    elif table.name == "users" and column.name == "is_active": row[column.name] = True
                    elif table.name == "documents" and column.name == "retention_until": row[column.name] = date.today() + timedelta(days=900)
                    elif table.name in ("posting_runs", "accounting_jobs") and column.name == "state": row[column.name] = "done"
                    elif table.name == "validation_runs" and column.name == "sources": row[column.name] = [dict(id=ids[("documents", "id")])]
                    elif column.primary_key and "INT" in str(column.type).upper(): continue
                    elif column.nullable or (column.server_default is not None): continue
                    else: row[column.name] = value(table, column)
                try:
                    async with db.begin_nested():
                        result = await db.execute(insert(table).values(**row).returning(*table.primary_key.columns))
                        for column, key in zip(table.primary_key.columns, result.one()):
                            ids[(table.name, column.name)] = key
                except Exception as error:
                    raise AssertionError(f"{table.name}: {str(error)[:300]}")

    async def counts(self):
        """{(table, company)}: rows, for every table that names a company."""
        found = {}
        async with self.engine.connect() as db:
            for table in self.meta.tables.values():
                if "client_id" in table.c or table.name == "clients":
                    column = table.c.id if table.name == "clients" else table.c.client_id
                    for company, n in (await db.execute(select(column, func.count()).group_by(column))).all():
                        found[(table.name, company)] = n
                elif table.name not in KEPT:
                    found[(table.name, "-")] = (await db.execute(select(func.count()).select_from(table))).scalar_one()
        return found

    async def call(self, action, *args, user="A-ca", bucket=None):
        async with self.sessions() as db:
            with patch.object(life, "_s3", lambda: bucket):
                return await getattr(life, action)(db, *args, await db.get(User, user))

    async def refused(self, words, action, *args, **more):
        before = await self.counts()
        with self.assertRaises(HTTPException) as caught:
            await self.call(action, *args, **more)
        self.assertIn(words, caught.exception.detail)
        self.assertEqual(await self.counts(), before)

    async def change(self, model, where, **values):
        async with self.sessions() as db:
            for row in (await db.execute(select(model).where(where))).scalars().all():
                for key, value in values.items(): setattr(row, key, value)
            await db.commit()

    async def test_erasing_one_test_company_leaves_nothing_of_it_and_everything_else(self):
        await self.fill("A", "one", is_test=True, trn="1")
        await self.fill("A", "two", is_test=True, trn="2")
        await self.fill("B", "three", is_test=True, trn="1")
        start = await self.counts()
        covered = {t for t, company in start if company == "one"}
        self.assertGreaterEqual(len(covered), 24, covered)
        mine = "documents/test/A/one/a.pdf"
        name = "Juniper Test LLC"
        bucket = Bucket(mine, "documents/test/A/two/a.pdf", "documents/test/B/three/a.pdf", purge="documents/test/")
        await self.refused("Archive this company first", "erase", "one", name)
        await self.refused("not found", "erase", "three", name)
        await self.refused("not found", "archive", "one", user="B-ca")
        await self.call("archive", "one")
        await self.refused("exactly as shown", "erase", "one", "juniper test llc")
        await self.change(Document, Document.client_id == "one", legal_hold=True)
        await self.refused("legal hold", "erase", "one", name)
        await self.change(Document, Document.client_id == "one", legal_hold=False)
        await self.change(AccountingJob, AccountingJob.client_id == "one", state="running", lease_until=datetime.utcnow() + timedelta(minutes=5))
        await self.refused("still working", "erase", "one", name)
        await self.change(AccountingJob, AccountingJob.client_id == "one", state="queued", lease_until=None)
        await self.change(Voucher, Voucher.client_id == "one", status="posting_to_tally")
        await self.refused("on its way to Tally", "erase", "one", name)
        await self.change(Voucher, Voucher.client_id == "one", status="draft")
        await self.change(User, User.id == "A-ca", role="ca_staff")
        await self.refused("Only a CA admin", "erase", "one", name)
        await self.change(User, User.id == "A-ca", role="ca_admin")
        before = await self.counts()
        record = await self.call("erase", "one", name, bucket=bucket)
        after = await self.counts()
        self.assertEqual({k for k in after if k[1] == "one" and k[0] != "validation_changes"}, set())
        others = lambda rows: {k: v for k, v in rows.items() if k[1] in ("two", "three") and k[0] != "validation_changes"}
        self.assertEqual(others(after), others(before))
        for table in ("chat_messages", "bank_transactions", "validation_runs"):
            if (table, "-") in before:
                self.assertEqual(after[(table, "-")], before[(table, "-")] - 1, table)
        self.assertEqual((record.files_state, record.files, record.company_name, record.actor), ("removed", [], name, "A@x.test"))
        self.assertEqual((bucket.old, mine in bucket.live), ({"documents/test/A/two/a.pdf", "documents/test/B/three/a.pdf"}, False))
        self.assertEqual((record.counts["documents"], record.counts["vouchers"]), (1, 1))

    async def test_a_real_company_is_kept_for_as_long_as_the_law_needs(self):
        await self.fill("A", "one", is_test=False, trn="1")
        name = "Juniper Test LLC"
        await self.call("archive", "one")
        await self.refused("must be kept until", "erase", "one", name)
        # The document rule alone has passed, but an entry went to Tally.
        await self.change(Document, Document.client_id == "one", retention_until=date.today() - timedelta(days=1))
        await self.change(Voucher, Voucher.client_id == "one", tally_verified_at=datetime.utcnow(), voucher_date=date.today())
        await self.refused(f"31 December {date.today().year + 8}", "erase", "one", name)
        await self.refused("already marked", "mark_test", "one", name)
        await self.change(Voucher, Voucher.client_id == "one", voucher_date=date(2015, 1, 1))
        record = await self.call("erase", "one", name, bucket=Bucket("documents/test/A/one/a.pdf"))
        self.assertFalse(record.was_test)

    async def test_an_older_company_can_be_marked_once_and_storage_faults_are_told(self):
        await self.fill("A", "one", trn="1")
        name = "Juniper Test LLC"
        await self.call("archive", "one")
        await self.refused("must be kept until", "erase", "one", name)
        await self.refused("exactly as shown", "mark_test", "one", "Juniper")
        await self.call("mark_test", "one", name)
        await self.refused("already marked", "mark_test", "one", name)
        key = "documents/test/A/one/a.pdf"
        record = await self.call("erase", "one", name, bucket=Bucket(key, down=True))
        self.assertEqual((record.files_state, record.files), ("pending", [key]))
        for bucket, state in ((Bucket(key), "recoverable"), (Bucket(key, purge="documents/test/"), "removed")):
            async with self.sessions() as db:
                with patch.object(life, "_s3", lambda: bucket):
                    row = await life.remove_files(db, await db.get(CompanyErasure, record.id))
            self.assertEqual(row.files_state, state)
            self.assertIn({"recoverable": "AWS still keeps an earlier copy of 1 file.", "removed": "gone for good"}[state],
                          life.erasure_view(row)["files_message"])

    async def test_archiving_hides_a_company_and_frees_its_tax_number(self):
        from app.api.v1 import clients, dashboard, documents, vouchers
        from app.schemas.client import ClientCreate, ClientUpdate
        await self.fill("A", "one", trn="1")
        async with self.sessions() as db:
            db.add(Client(id="pc2", tenant_id="A", parent_client_id="one", name="Juniper Test LLC", trn="1", is_active=True,
                          tally_inventory_mappings={}, tally_setup={}))
            await db.commit()
        async def seen():
            async with self.sessions() as db:
                user = await db.get(User, "A-ca")
                stats = (await dashboard.get_dashboard(db, user))["stats"]
                return (len(await clients.list_clients(0, 50, db, user)), len(await documents.list_documents(None, None, db, user)),
                        len(await vouchers.list_vouchers(None, None, True, db, user)), stats["documents"], stats["vouchers"])
        async def create(trn, **more):
            async with self.sessions() as db:
                with patch("app.services.subscriptions.check_capacity", nothing):
                    made = await clients.create_client(ClientCreate(name="New", trn=trn, **more), db, await db.get(User, "A-ca"))
                await db.commit()
                return made
        async def nothing(*args): return None
        self.assertEqual(await seen(), (1, 1, 1, 1, 1))
        with self.assertRaises(HTTPException) as caught: await create("1")
        self.assertIn("already in your client list", caught.exception.detail)
        await self.call("archive", "one")
        self.assertEqual(await seen(), (0, 0, 0, 0, 0))
        made = await create("1", is_test=True)
        self.assertTrue(made["is_test"])
        with patch("app.services.subscriptions.check_capacity", nothing):
            await self.refused("New already uses this TRN", "restore", "one")
            await self.call("archive", made["id"])
            await self.call("restore", "one")
        self.assertEqual(await seen(), (1, 1, 1, 1, 1))
        async with self.sessions() as db:
            self.assertTrue((await db.get(Client, "pc2")).is_active)
            with self.assertRaises(HTTPException):
                await clients.update_client("one", ClientUpdate(is_active=False), db, await db.get(User, "A-ca"))
            view = await clients.archived_clients(db, await db.get(User, "A-ca"))
        self.assertEqual([c["name"] for c in view["companies"]], ["New"])
        self.assertEqual(view["companies"][0]["blocked"], [])

    def test_only_test_companies_use_the_erasable_folder(self):
        for mark, folder in ((True, "documents/test/t/c/x.pdf"), (False, "documents/t/c/x.pdf"), (None, "documents/t/c/x.pdf")):
            self.assertEqual(life.file_key("t", Client(id="c", is_test=mark), "x.pdf"), folder)
        self.assertEqual(life.file_key("t", None, "x.pdf"), "documents/t/unassigned/x.pdf")


if __name__ == "__main__":
    unittest.main()
