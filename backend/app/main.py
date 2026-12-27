from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
import asyncio

from app.core.tally_tunnel import tunnel_manager
from app.api.v1 import api_router
from app.core.health import router as health_router
from app.services.tally_queue import run_alert_loop


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup — background check for vouchers stuck in the Tally queue
    alert_task = asyncio.create_task(run_alert_loop())
    from app.services.accounting_jobs import run_accounting_worker
    accounting_tasks=[asyncio.create_task(run_accounting_worker()) for _ in range(settings.ACCOUNTING_WORKERS)]
    from app.services.trial_notices import run_notices
    accounting_tasks.append(asyncio.create_task(run_notices()))
    from app.services.validation_runner import validation_worker
    accounting_tasks.append(asyncio.create_task(validation_worker()))
    from app.services.continuous_validation import worker as continuous_worker
    accounting_tasks.append(asyncio.create_task(continuous_worker()))
    app.state.accounting_tasks=accounting_tasks
    yield
    # Shutdown
    alert_task.cancel()
    for task in accounting_tasks: task.cancel()
    await asyncio.gather(alert_task,*accounting_tasks,return_exceptions=True)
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
app.include_router(health_router)


@app.get("/")
async def root():
    return {
        "app": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "status": "running",
    }


from app.services.linked_tally import LinkedPostingError
from fastapi.responses import JSONResponse

@app.exception_handler(LinkedPostingError)
async def tally_operation_conflict(request, exc):
    return JSONResponse(status_code=409, content={"detail": str(exc)})
