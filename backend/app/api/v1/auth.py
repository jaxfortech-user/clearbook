from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from app.core.database import get_db
from app.core.deps import require_ca_admin, get_current_user
from app.core.security import hash_password, verify_password, create_access_token, decode_token
from app.models.user import User
from app.schemas.auth import LoginRequest, TokenResponse, UserCreate, UserResponse

router = APIRouter(prefix="/auth", tags=["auth"])
bearer_scheme = HTTPBearer()


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(
    payload: UserCreate,
    db: AsyncSession = Depends(get_db),
    creator: User = Depends(require_ca_admin),
):
    if payload.role not in ("ca_staff", "ca_admin"):
        raise HTTPException(status_code=400, detail="Only CA staff and CA admin roles can be provisioned here")
    if payload.role == "ca_admin" and creator.role != "super_admin":
        raise HTTPException(status_code=403, detail="Only a super admin can provision another CA admin")
    tenant_id = payload.tenant_id if creator.role == "super_admin" else creator.tenant_id
    if not tenant_id:
        raise HTTPException(status_code=400, detail="A tenant is required when provisioning an account")
    result = await db.execute(select(User).where(User.email == payload.email.lower()))
    if result.scalar_one_or_none():
        raise HTTPException(status_code=400, detail="Email already registered")
    from app.services.subscriptions import check_capacity, subscription
    if await subscription(db, tenant_id):
        from app.services.signup import Start
        try:
            Start.address(payload.email)
        except ValueError:
            raise HTTPException(422, "Enter a valid business email")
        if len(payload.password) < 12 or len(payload.password.encode()) > 72:
            raise HTTPException(422, "Password must have at least 12 characters and at most 72 bytes")
    await check_capacity(db, tenant_id, User)
    user = User(
        email=payload.email.strip().lower(),
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name,
        role=payload.role,
        tenant_id=tenant_id,
    )
    db.add(user)
    from sqlalchemy.exc import IntegrityError
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(409, "Account already registered") from exc
    await db.refresh(user)
    return user


@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(User).where(User.email == payload.email.lower()))
    user = result.scalar_one_or_none()
    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return await issue_session(db, user)


async def issue_session(db, user):
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account disabled")
    from app.services.subscriptions import subscription
    sub = await subscription(db, user.tenant_id)
    if sub and sub.suspended:
        raise HTTPException(403, "Firm suspended. Contact support.")
    token = create_access_token({
        "sub": user.id,
        "email": user.email,
        "role": user.role,
        "tenant_id": user.tenant_id,
    })
    return TokenResponse(
        access_token=token,
        user_id=user.id,
        email=user.email,
        full_name=user.full_name,
        role=user.role,
        tenant_id=user.tenant_id,
    )


@router.get("/me", response_model=UserResponse)
async def get_me(user: User = Depends(get_current_user)):
    return user
