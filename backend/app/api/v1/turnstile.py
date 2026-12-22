from fastapi import APIRouter, Depends

from app.core.config import settings
from app.core.deps import require_super_admin
from app.services import turnstile

router = APIRouter(tags=["Turnstile"])


@router.post("/admin/turnstile")
async def check_turnstile(payload: turnstile.CaptchaCheck, admin=Depends(require_super_admin)):
    await turnstile.throttle("admin-turnstile", str(admin.id), 20, 600)
    await turnstile.verify_captcha(payload)
    return {"verified": True, "hostname": settings.SIGNUP_HOSTNAME}
