"""Authentication and client isolation for every Tally administration route."""
from fastapi import Depends, HTTPException, Request
from sqlalchemy import select
from app.core.database import get_db
from app.core.deps import get_current_user
from app.models.client import Client

async def tally_access(request: Request, db=Depends(get_db), user=Depends(get_current_user)):
    client_id = request.path_params.get("client_id") or request.query_params.get("client_id")
    if not client_id and request.method in ("POST", "PUT", "PATCH"):
        try:
            body = await request.json()
            client_id = body.get("client_id") if isinstance(body, dict) else None
        except ValueError:
            pass
    if client_id:
        query = select(Client).where(Client.id == client_id)
        if user.role != "super_admin":
            query = query.where(Client.tenant_id == user.tenant_id)
        if (await db.execute(query)).scalar_one_or_none() is None:
            raise HTTPException(404, "Client not found")
    return user
