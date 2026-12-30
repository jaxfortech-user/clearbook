"""Permanently purge all company-scoped Clearbook records for one tenant.

This is an operator-only, one-off maintenance command. It previews by default.
Execution requires an exact client-ID and record-count confirmation copied from
the preview, and it refuses to run if any document is on legal hold.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from graphlib import TopologicalSorter, CycleError
from urllib.parse import urlparse

import boto3
from sqlalchemy import MetaData, and_, delete, exists, func, literal, or_, select

from app.core.config import settings
from app.core.database import engine


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--actor", required=True, help="Existing Jaxfor account email")
    parser.add_argument("--execute", action="store_true", help="Perform the purge; default is preview only")
    parser.add_argument("--confirm-client-ids", default="", help="Comma-separated exact IDs printed by preview")
    parser.add_argument("--confirm-documents", type=int, help="Exact document count printed by preview")
    parser.add_argument("--confirm-s3-objects", type=int, help="Exact S3 object count printed by preview")
    return parser.parse_args()


def _company_ids_arg(value: str) -> set[str]:
    return {item.strip() for item in value.split(",") if item.strip()}


async def _load_metadata(metadata: MetaData, connection) -> None:
    await connection.run_sync(lambda sync_connection: metadata.reflect(bind=sync_connection, schema="public"))


def _s3_client():
    return boto3.client(
        "s3",
        region_name=settings.AWS_REGION,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
    )


async def _s3_objects(tenant_id: str, client_ids: set[str], document_keys: set[str]) -> set[tuple[str, str | None]]:
    client = _s3_client()
    prefixes = {f"documents/{tenant_id}/", f"documents/test/{tenant_id}/"}
    prefixes.update(f"documents/{client_id}/" for client_id in client_ids)
    found: set[tuple[str, str | None]] = set()
    for prefix in sorted(prefixes):
        paginator = client.get_paginator("list_object_versions")
        for page in paginator.paginate(Bucket=settings.S3_BUCKET_NAME, Prefix=prefix):
            for row in page.get("Versions", []):
                found.add((row["Key"], row.get("VersionId")))
            for row in page.get("DeleteMarkers", []):
                found.add((row["Key"], row.get("VersionId")))

    allowed = tuple(prefixes)
    unexpected = sorted(key for key in document_keys if not key.startswith(allowed))
    if unexpected:
        raise RuntimeError(f"Refusing unexpected document storage key(s): {len(unexpected)}")
    listed_keys = {key for key, _ in found}
    missing = document_keys - listed_keys
    if missing:
        raise RuntimeError(f"Database documents reference missing S3 object(s): {len(missing)}")
    return found


def _delete_order(metadata: MetaData) -> list:
    tables = list(metadata.tables.values())
    by_name = {table.name: table for table in tables}
    parents: dict[str, set[str]] = {table.name: set() for table in tables}
    for child in tables:
        for constraint in child.foreign_key_constraints:
            elements = list(constraint.elements)
            if not elements:
                continue
            parent_name = elements[0].column.table.name
            if parent_name != child.name:
                parents[child.name].add(parent_name)
    try:
        return [by_name[name] for name in reversed(list(TopologicalSorter(parents).static_order()))]
    except CycleError as exc:
        raise RuntimeError("Database foreign-key cycle found; refusing purge until reviewed") from exc


def _row_predicates(metadata: MetaData, tenant_id: str, client_ids: set[str]) -> dict:
    predicates = {}
    for table in metadata.tables.values():
        if table.name == "clients" and "id" in table.c:
            predicates[table] = table.c.id.in_(client_ids) if client_ids else literal(False)
        elif table.name == "documents" and "tenant_id" in table.c:
            # Includes tenant uploads that were not assigned to a company.
            predicates[table] = table.c.tenant_id == tenant_id
        elif "client_id" in table.c:
            predicates[table] = table.c.client_id.in_(client_ids) if client_ids else literal(False)

    order = list(reversed(_delete_order(metadata)))  # parents before children for predicate propagation
    for child in order:
        if child in predicates:
            continue
        dependent = []
        for constraint in child.foreign_key_constraints:
            elements = list(constraint.elements)
            if not elements:
                continue
            parent = elements[0].column.table
            parent_predicate = predicates.get(parent)
            if parent_predicate is None:
                continue
            links = [element.column == child.c[element.parent.name] for element in elements]
            dependent.append(exists(select(literal(1)).select_from(parent).where(and_(*links, parent_predicate))))
        if dependent:
            predicates[child] = or_(*dependent)
    return predicates


async def _run() -> int:
    args = _parse_args()
    database_host = urlparse(settings.DATABASE_URL).hostname or "unknown"
    print(f"Database host: {database_host}")

    metadata = MetaData()
    async with engine.connect() as connection:
        await _load_metadata(metadata, connection)
        required_tables = {"public.users", "public.clients", "public.documents"}
        if not required_tables.issubset(metadata.tables):
            raise RuntimeError("Required public database tables are missing")
        users = metadata.tables["public.users"]
        clients = metadata.tables["public.clients"]
        documents = metadata.tables["public.documents"]

        user = (await connection.execute(
            select(users.c.id, users.c.tenant_id, users.c.role)
            .where(func.lower(users.c.email) == args.actor.strip().lower())
        )).mappings().one_or_none()
        if not user or not user["tenant_id"]:
            raise RuntimeError("Actor not found or not attached to a tenant; refusing purge")
        tenant_id = user["tenant_id"]

        client_rows = (await connection.execute(
            select(clients.c.id, clients.c.name, clients.c.is_active)
            .where(clients.c.tenant_id == tenant_id)
            .order_by(clients.c.name)
        )).mappings().all()
        client_ids = {row["id"] for row in client_rows}

        doc_columns = {column.name for column in documents.columns}
        doc_query = select(documents.c.id)
        if "s3_key" in doc_columns:
            doc_query = select(documents.c.id, documents.c.s3_key)
        doc_query = doc_query.where(documents.c.tenant_id == tenant_id)
        doc_rows = (await connection.execute(doc_query)).mappings().all()
        document_ids = {row["id"] for row in doc_rows}
        document_keys = {row["s3_key"] for row in doc_rows if row.get("s3_key")}

        held = 0
        if "legal_hold" in doc_columns:
            held = (await connection.execute(
                select(func.count()).select_from(documents).where(
                    documents.c.tenant_id == tenant_id,
                    documents.c.legal_hold.is_(True),
                )
            )).scalar_one()

        storage_objects = await _s3_objects(tenant_id, client_ids, document_keys)
        predicates = _row_predicates(metadata, tenant_id, client_ids)
        counts = {}
        for table, predicate in predicates.items():
            counts[table.name] = (await connection.execute(
                select(func.count()).select_from(table).where(predicate)
            )).scalar_one()

    print(f"Tenant ID: {tenant_id}")
    print(f"Companies: {len(client_rows)}")
    for row in client_rows:
        print(f"  {row['name']} | id={row['id']} | active={row['is_active']}")
    print(f"Documents: {len(document_ids)} | legal holds: {held}")
    print(f"S3 object versions and delete markers: {len(storage_objects)}")
    print("Database rows selected for deletion:")
    for name, count in sorted(counts.items()):
        if count:
            print(f"  {name}: {count}")

    if held:
        print("PURGE BLOCKED: legal-hold documents must be resolved by the data owner first.")
        return 2
    if not args.execute:
        print("PREVIEW ONLY. No data was changed.")
        print("To execute, pass --execute, --confirm-client-ids with the exact IDs above, and both exact counts.")
        print(f"Example confirmation values: --confirm-documents {len(document_ids)} --confirm-s3-objects {len(storage_objects)}")
        return 0

    expected_ids = _company_ids_arg(args.confirm_client_ids)
    if expected_ids != client_ids:
        raise RuntimeError("Company IDs changed since preview; rerun preview and confirm the exact current IDs")
    if args.confirm_documents != len(document_ids) or args.confirm_s3_objects != len(storage_objects):
        raise RuntimeError("Document or S3 count changed since preview; rerun preview and confirm exact counts")
    if not client_ids:
        raise RuntimeError("No companies found; refusing an empty-scope purge")

    async with engine.begin() as connection:
        # Re-check the critical scope inside the write transaction.
        current = (await connection.execute(
            select(clients.c.id).where(clients.c.tenant_id == tenant_id)
        )).scalars().all()
        if set(current) != client_ids:
            raise RuntimeError("Company list changed during purge; transaction rolled back")
        for table in _delete_order(metadata):
            predicate = predicates.get(table)
            if predicate is None:
                continue
            result = await connection.execute(delete(table).where(predicate))
            if result.rowcount:
                print(f"Deleted {result.rowcount} rows from {table.name}")

    # S3 is outside the database transaction. Delete only exact tenant/client prefixes.
    if storage_objects:
        client = _s3_client()
        objects = sorted(storage_objects)
        for start in range(0, len(objects), 1000):
            batch = objects[start:start + 1000]
            response = client.delete_objects(
                Bucket=settings.S3_BUCKET_NAME,
                Delete={"Objects": [
                    {"Key": key, **({"VersionId": version_id} if version_id else {})}
                    for key, version_id in batch
                ], "Quiet": True},
            )
            errors = response.get("Errors", [])
            if errors:
                print(f"S3 deletion errors: {len(errors)}. Rerun preview with the same tenant/client IDs to find remaining objects.")
                return 3

    print("PURGE COMPLETE: company records and matching S3 document objects were removed.")
    print("The Jaxfor tenant user and subscription/account records were retained. Tally was not changed.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(_run()))
    except Exception as exc:
        print(f"PURGE ABORTED: {exc}", file=sys.stderr)
        sys.exit(1)
