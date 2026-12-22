"""Shared signup verification and throttling, independent of trial enrollment."""
import hashlib
import hmac

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.config import settings


class CaptchaCheck(BaseModel):
    captcha: str = Field(min_length=1, max_length=2048)


def digest(value):
    return hmac.new(settings.SECRET_KEY.encode(), ("signup:"+value).encode(), "sha256").hexdigest()


async def throttle(scope, value, ceiling, seconds):
    key = f"jaxfor:{scope}:{digest(value)}"
    try:
        async with Redis.from_url(settings.REDIS_URL, socket_timeout=3, socket_connect_timeout=3) as redis:
            count = await redis.eval("""
                local n=redis.call('INCR',KEYS[1])
                if n==1 then redis.call('EXPIRE',KEYS[1],ARGV[1]) end
                return n
            """, 1, key, seconds)
    except (RedisError, OSError) as exc:
        raise HTTPException(503, "Usage checks unavailable. Please try again later.") from exc
    if count > ceiling:
        raise HTTPException(429, "Too many requests. Please try again later.")


async def verify_captcha(payload: CaptchaCheck):
    if not settings.SIGNUP_TURNSTILE_SECRET or not settings.SIGNUP_HOSTNAME:
        raise HTTPException(503, "Turnstile configuration is incomplete.")
    try:
        async with httpx.AsyncClient(timeout=6) as client:
            response = await client.post("https://challenges.cloudflare.com/turnstile/v0/siteverify",
                data={"secret": settings.SIGNUP_TURNSTILE_SECRET, "response": payload.captcha})
            response.raise_for_status()
            result = response.json()
    except (ValueError, httpx.HTTPError) as exc:
        raise HTTPException(503, "Verification unavailable. Please try again.") from exc
    if not isinstance(result, dict) or type(result.get("success")) is not bool:
        raise HTTPException(503, "Verification unavailable. Please try again.")
    if (not result["success"] or result.get("hostname") != settings.SIGNUP_HOSTNAME
            or result.get("action") != "signup"):
        raise HTTPException(400, "Complete the security check again.")
