"""Self-service enrollment. No tenant or password is stored before verification."""
import asyncio
from datetime import datetime, timedelta
import hashlib
import hmac
import re
import secrets
import unicodedata
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.security import hash_password
from app.models.subscription import Challenge, Subscription
from app.models.tenant import Tenant
from app.models.user import User
from app.services.turnstile import CaptchaCheck, digest, throttle, verify_captcha
from app.services.audit_service import log
from app.services.email_delivery import email_ready, send_email


def enabled():
    if not (settings.SIGNUP_ENABLED and settings.SIGNUP_TURNSTILE_SECRET and
            settings.SIGNUP_HOSTNAME and (email_ready() or settings.SIGNUP_GOOGLE_CLIENT_ID)):
        raise HTTPException(503, "Registration is unavailable. Contact support.")


class Start(CaptchaCheck):
    google_token: SecretStr | None = Field(None, max_length=8192)
    email: str = Field(max_length=254)

    @field_validator("email")
    @classmethod
    def address(cls, raw):
        email = raw.strip().lower()
        if not re.fullmatch(r"[a-z0-9._%+\-]{1,64}@[a-z0-9-]+(?:\.[a-z0-9-]+)+", email):
            raise ValueError("Enter a valid business email")
        domain = email.split("@")[1]
        for blocked in settings.SIGNUP_BLOCKED_DOMAINS.lower().split(","):
            if blocked.strip() and ("."+domain).endswith("."+blocked.strip()):
                raise ValueError("Use a permanent business email")
        return email


class Finish(BaseModel):
    model_config = {"str_strip_whitespace": True, "extra": "forbid"}
    email: str = Field(max_length=254)
    code: str | None = Field(None, pattern=r"^[0-9]{6}$")
    google_proof: SecretStr | None = Field(None, max_length=64)
    firm: str = Field(min_length=2, max_length=160)
    name: str = Field(min_length=2, max_length=120)
    # The calling code belongs to the contact, independently of the firm's country.
    mobile: str = Field(pattern=r"^\+(?:91[6-9][0-9]{9}|9715[024568][0-9]{7})$")
    country: str = Field(min_length=2, max_length=80)
    password: SecretStr | None = None
    accepted: bool = Field(strict=True)
    terms_version: str = Field(min_length=1, max_length=64)


async def start(db, payload, ip):
    enabled()
    await throttle("signup-ip", ip, 15, 3600)
    await verify_captcha(payload)
    email = payload.email
    await throttle("signup-email", email, 4, 3600)
    await throttle("signup-resend", email, 1, 60)
    claims = await google_identity(payload.google_token) if payload.google_token is not None else None
    if claims and claims["email"].lower() != email:
        raise HTTPException(400, "Google and registration email must match.")
    # Only Gmail and hosted Workspace addresses can replace mailbox verification.
    skip_email = bool(claims and (email.endswith("@gmail.com") or
                      (isinstance(claims.get("hd"), str) and claims["hd"].strip())))
    if not skip_email and not email_ready():
        raise HTTPException(503, "Email verification is currently unavailable.")
    code = secrets.token_urlsafe(32) if skip_email else f"{secrets.randbelow(1000000):06d}"
    row = (await db.execute(select(Challenge).where(Challenge.email == email).with_for_update())).scalar_one_or_none()
    if not row:
        row = Challenge(email=email)
        db.add(row)
    row.google_subject = claims["sub"] if claims else None
    row.issued, row.attempts, row.digest = datetime.utcnow(), 0, digest(email+":"+code)
    await db.flush()
    if skip_email:
        await db.commit()
        return {"sent": False, "google_proof": code, "name": claims.get("name", "")}
    try:
        await send_email(email, "Verify your Jaxfor Finance email",
            f"Your verification code is {code}. It expires in 10 minutes. Never share this code. If you did not request it, ignore this email.")
    except Exception as exc:
        raise HTTPException(503, "Could not send the code. Please try again later.") from exc
    await db.commit()
    return {"sent": True}


async def google_identity(token):
    if not settings.SIGNUP_GOOGLE_CLIENT_ID:
        raise HTTPException(403, "Google sign-in unavailable")
    from google.oauth2 import id_token
    from google.auth.transport.requests import Request
    try:
        claims = await asyncio.wait_for(asyncio.to_thread(id_token.verify_oauth2_token,
            token.get_secret_value(), Request(), settings.SIGNUP_GOOGLE_CLIENT_ID), 10)
    except Exception as exc:
        raise HTTPException(400, "Google verification failed. Sign in again.") from exc
    if (not isinstance(claims, dict) or claims.get("email_verified") is not True
            or not isinstance(claims.get("sub"), str) or not claims["sub"].strip()
            or not isinstance(claims.get("email"), str) or not claims["email"].strip()):
        raise HTTPException(400, "Use a verified Google account.")
    return claims


async def finish(db, payload):
    enabled()
    email = payload.email.lower()
    if payload.terms_version != settings.SIGNUP_TERMS_VERSION:
        raise HTTPException(409, "The registration terms changed. Refresh and review them before continuing.")
    google = payload.google_proof is not None
    if google:
        if payload.code is not None or payload.password is not None:
            raise HTTPException(422, "Choose one verification method.")
        proof = payload.google_proof.get_secret_value()
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", proof):
            raise HTTPException(400, "Invalid Google registration. Start again.")
        # The existing non-null password column receives an unguessable, discarded credential.
        password = secrets.token_urlsafe(32)
    else:
        if not payload.code or not payload.password:
            raise HTTPException(422, "Enter the email code and password.")
        proof = payload.code
        password = payload.password.get_secret_value()
    if not payload.accepted or len(password) < 12 or len(password.encode()) > 72:
        raise HTTPException(422, "Accept the policies and use a password of at least 12 characters and up to 72 bytes.")
    row = (await db.execute(select(Challenge).where(Challenge.email == email).with_for_update())).scalar_one_or_none()
    if not row or row.issued <= datetime.utcnow()-timedelta(minutes=10) or row.attempts >= 5:
        raise HTTPException(400, "Request a new verification code.")
    if (google and not row.google_subject) or not hmac.compare_digest(row.digest, digest(email+":"+proof)):
        row.attempts += 1
        await db.commit()
        raise HTTPException(400, "Invalid verification code.")
    if (await db.execute(select(User.id).where(func.lower(User.email) == email))).first():
        raise HTTPException(409, "Email already registered. Sign in instead.")
    subject = row.google_subject
    normalized = "".join(c for c in unicodedata.normalize("NFKC", payload.firm).casefold() if c.isalnum())
    if len(normalized) < 2:
        raise HTTPException(422, "Enter the registered firm name.")
    firm_key = hashlib.sha256(normalized.encode()).hexdigest()
    if (await db.execute(select(Tenant.id).where(func.lower(Tenant.name) == payload.firm.lower()))).first():
        raise HTTPException(409, "Firm already exists. Contact your administrator.")
    tenant = Tenant(id=str(uuid4()), name=payload.firm, slug="firm-"+uuid4().hex,
                    contact_email=email, contact_phone=payload.mobile, plan="trial")
    owner = User(id=str(uuid4()), email=email, full_name=payload.name, tenant_id=tenant.id,
                 role="ca_admin", hashed_password=await asyncio.to_thread(hash_password, password))
    now = datetime.utcnow()
    try:
        db.add(tenant)
        await db.flush()
        db.add(owner)
        db.add(Subscription(tenant_id=tenant.id, firm_key=firm_key, owner_id=owner.id,
            google_subject=subject, country=payload.country, terms_version=settings.SIGNUP_TERMS_VERSION,
            start=now, end=now+timedelta(days=7)))
        await db.delete(row)
        await log(db, "tenant", tenant.id, "trial_started", tenant_id=tenant.id, actor=email,
                  details={"terms_version": settings.SIGNUP_TERMS_VERSION})
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Firm or account already registered. Contact support.") from exc
    return owner
