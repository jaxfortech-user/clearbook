from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
import asyncio

from app.core.tally_tunnel import tunnel_manager
from app.api.v1 import api_router
from app.services.tally_queue import run_alert_loop


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup — background check for vouchers stuck in the Tally queue
    alert_task = asyncio.create_task(run_alert_loop())
    yield
    # Shutdown
    alert_task.cancel()
    await tunnel_manager.disconnect_all()


app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    debug=settings.DEBUG,
    redirect_slashes=False,
    lifespan=lifespan,
    # Disable docs in production
    docs_url=None if not settings.DEBUG else "/docs",
    redoc_url=None if not settings.DEBUG else "/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_origin_regex=r"^https://clearbook-[a-z0-9-]+-jaxfor\.vercel\.app$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_router)


@app.get("/")
async def root():
    return {
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "status": "running",
    }


@app.get("/health")
async def health():
    return {
        "status": "ok",
        "connected_tally_clients": tunnel_manager.connection_count(),
    }