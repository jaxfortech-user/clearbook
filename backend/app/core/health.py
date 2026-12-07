"""
Health check endpoint.

GET /health — no auth required.
Used by:
  - GitHub Actions CI/CD (curl health check after deploy)
  - Docker HEALTHCHECK instruction
  - AWS ALB / Route 53 health checks (if added later)
"""
from fastapi import APIRouter,Request

from app.core.tally_tunnel import tunnel_manager
from app.core.config import settings
from app.core.database import AsyncSessionLocal
from sqlalchemy import text
from fastapi import HTTPException
from pathlib import Path
from alembic.config import Config
from alembic.script import ScriptDirectory

router = APIRouter()


@router.get("/health", tags=["health"])
async def health():
    return {
        "status": "ok",
        "release": settings.RELEASE_SHA,
        "connected_tally_clients": tunnel_manager.connection_count(),
    }


@router.get("/health/ready", tags=["health"])
async def readiness(request:Request=None):
    try:
        if request is not None:
            workers=getattr(request.app.state,'accounting_tasks',[])
            if not workers or any(worker.done() for worker in workers): raise ValueError('Accounting worker is unavailable')
        async with AsyncSessionLocal() as db:
            await db.execute(text("SELECT 1"))
            revisions = set((await db.execute(text("SELECT version_num FROM alembic_version"))).scalars().all())
        alembic_ini = Path(__file__).resolve().parents[2] / "alembic.ini"
        expected_revisions = set(ScriptDirectory.from_config(Config(str(alembic_ini))).get_heads())
        if not revisions or revisions != expected_revisions:
            raise ValueError("Database schema is not current")
        return {"status": "ready", "release": settings.RELEASE_SHA,
                "database_revision": ",".join(sorted(revisions))}
    except Exception:
        raise HTTPException(503, "Database readiness check failed")
