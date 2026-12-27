"""
/api/auth  — register, login, logout, me
JWT-based auth, 3-day expiry, bcrypt passwords. Users live in hosted
Postgres (Neon) via db_postgres; 503 when DATABASE_URL is not configured.
The JWT is delivered only as an httpOnly cookie (Authorization: Bearer is
still accepted for non-browser API clients); responses never include it.

NOTE: no `from __future__ import annotations` here — string annotations
break FastAPI's type resolution when slowapi's limiter decorator wraps the
endpoint (the wrapper's __globals__ is slowapi's module, not this one).
"""
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated, Optional

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import JWTError, jwt
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, EmailStr, field_validator

from db_postgres import get_pg, init_postgres, postgres_enabled
from ratelimit import limiter

router = APIRouter()
bearer_opt = HTTPBearer(auto_error=False)  # optional — cookie or Authorization header

AUTH_COOKIE = "ta_session"                 # httpOnly session cookie (preferred)

# ── Config ────────────────────────────────────────────────────────────────────

SECRET_KEY  = os.getenv("JWT_SECRET", "").strip()
if not SECRET_KEY:
    # Never sign tokens with a hardcoded, publicly-known fallback secret.
    # Generate an ephemeral key instead: sessions simply won't survive restarts.
    import logging as _logging
    import secrets as _secrets
    SECRET_KEY = _secrets.token_urlsafe(48)
    _logging.getLogger(__name__).warning(
        "JWT_SECRET is not set — using an ephemeral random secret; "
        "existing tokens will be invalidated on every restart."
    )
ALGORITHM   = "HS256"
TOKEN_DAYS  = 3


# ── Pydantic models ───────────────────────────────────────────────────────────

class RegisterIn(BaseModel):
    email:    EmailStr
    username: str
    password: str

    @field_validator("username")
    @classmethod
    def username_clean(cls, v: str) -> str:
        v = v.strip()
        if len(v) < 3:
            raise ValueError("Username must be at least 3 characters")
        if not v.replace("_", "").replace("-", "").isalnum():
            raise ValueError("Username may only contain letters, numbers, hyphens, underscores")
        return v

    @field_validator("password")
    @classmethod
    def password_strong(cls, v: str) -> str:
        if len(v) < 8:
            raise ValueError("Password must be at least 8 characters")
        if not any(c.isupper() for c in v):
            raise ValueError("Password must contain at least one uppercase letter")
        if not any(c.isdigit() for c in v):
            raise ValueError("Password must contain at least one digit")
        return v


class LoginIn(BaseModel):
    login:    str   # email or username
    password: str


class UserOut(BaseModel):
    id:         str
    email:      str
    username:   str
    created_at: str


class SessionOut(BaseModel):
    expires_in: int  # seconds
    user:       UserOut


# ── Helpers ───────────────────────────────────────────────────────────────────

def _hash_password(plain: str) -> str:
    return bcrypt.hashpw(plain.encode(), bcrypt.gensalt(rounds=12)).decode()


def _verify_password(plain: str, hashed: str) -> bool:
    return bcrypt.checkpw(plain.encode(), hashed.encode())


def _create_token(user_id: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(days=TOKEN_DAYS)
    return jwt.encode(
        {"sub": user_id, "exp": expire},
        SECRET_KEY,
        algorithm=ALGORITHM,
    )


def _decode_token(token: str) -> str:
    """Returns user_id or raises HTTPException 401."""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token invalid or expired",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user_id = payload.get("sub")
    if not user_id or not isinstance(user_id, str):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token missing subject",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user_id


def _is_https(request: Request) -> bool:
    """True for direct HTTPS or behind a TLS-terminating proxy (Render etc.)."""
    if request.url.scheme == "https":
        return True
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return proto == "https"


def _set_auth_cookie(response: Response, request: Request, token: str) -> None:
    """httpOnly session cookie — JS/XSS can no longer read the JWT."""
    https = _is_https(request)
    response.set_cookie(
        key=AUTH_COOKIE,
        value=token,
        max_age=TOKEN_DAYS * 86400,
        httponly=True,
        secure=https,
        # Cross-site (Vercel frontend → Render API) needs SameSite=None; Secure.
        # Plain-HTTP local dev uses Lax (None without Secure is rejected).
        samesite="none" if https else "lax",
        path="/",
    )


def _clean_auth_cookie(response: Response, request: Request) -> None:
    https = _is_https(request)
    response.delete_cookie(
        key=AUTH_COOKIE,
        path="/",
        secure=https,
        httponly=True,
        samesite="none" if https else "lax",
    )


def _token_from(request: Request, creds: Optional[HTTPAuthorizationCredentials]) -> Optional[str]:
    """Cookie first, then Authorization: Bearer (kept for API clients)."""
    if creds is not None and creds.credentials:
        return creds.credentials
    return request.cookies.get(AUTH_COOKIE)


def _require_pg() -> None:
    """503 unless Postgres is configured and reachable."""
    if not postgres_enabled():
        raise HTTPException(status_code=503, detail="Auth not configured (DATABASE_URL missing)")
    try:
        init_postgres()
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Auth database unavailable: {e}")


def _user_out(row) -> UserOut:
    return UserOut(id=row["id"], email=row["email"], username=row["username"],
                   created_at=row["created_at"])


# ── Dependencies — use in any route ──────────────────────────────────────────

def get_current_user(
    request: Request,
    creds: Annotated[Optional[HTTPAuthorizationCredentials], Depends(bearer_opt)],
) -> dict:
    """FastAPI dependency. Returns user row dict or raises 401."""
    token = _token_from(request, creds)
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user_id = _decode_token(token)
    _require_pg()
    with get_pg() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE id = %s AND is_active", (user_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=401, detail="User not found or deactivated")
    return row


def get_optional_user(
    request: Request,
    creds: Annotated[Optional[HTTPAuthorizationCredentials], Depends(bearer_opt)],
) -> Optional[dict]:
    """
    User row dict when a valid session cookie or Bearer token is present,
    else None. Never raises 401 — for endpoints that serve both anon and
    logged-in users.
    """
    token = _token_from(request, creds)
    if not token:
        return None
    try:
        user_id = _decode_token(token)
    except HTTPException:
        return None
    if not postgres_enabled():
        return None
    try:
        with get_pg() as conn:
            return conn.execute(
                "SELECT * FROM users WHERE id = %s AND is_active", (user_id,)
            ).fetchone()
    except Exception:
        return None   # DB hiccup → treat as anon rather than failing the request


# ── Endpoints ─────────────────────────────────────────────────────────────────

@router.post("/api/auth/register", response_model=SessionOut, status_code=201)
@limiter.limit("10/minute")
def register(request: Request, response: Response, body: RegisterIn):
    _require_pg()
    now     = datetime.now(timezone.utc).isoformat()
    user_id = str(uuid.uuid4())

    try:
        with get_pg() as conn:
            existing = conn.execute(
                "SELECT id FROM users WHERE email = %s OR username = %s",
                (body.email, body.username),
            ).fetchone()
            if existing:
                raise HTTPException(status_code=409, detail="Email or username already taken")

            conn.execute(
                "INSERT INTO users (id, email, username, password_hash, created_at) VALUES (%s,%s,%s,%s,%s)",
                (user_id, body.email, body.username, _hash_password(body.password), now),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM users WHERE id = %s", (user_id,)).fetchone()
    except UniqueViolation:
        raise HTTPException(status_code=409, detail="Email or username already taken")

    token = _create_token(user_id)
    _set_auth_cookie(response, request, token)
    return SessionOut(expires_in=TOKEN_DAYS * 86400, user=_user_out(row))


@router.post("/api/auth/login", response_model=SessionOut)
@limiter.limit("10/minute")
def login(request: Request, response: Response, body: LoginIn):
    _require_pg()
    with get_pg() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE (email = %s OR username = %s) AND is_active",
            (body.login, body.login),
        ).fetchone()

    if not row or not _verify_password(body.password, row["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid credentials")

    token = _create_token(row["id"])
    _set_auth_cookie(response, request, token)
    return SessionOut(expires_in=TOKEN_DAYS * 86400, user=_user_out(row))


@router.post("/api/auth/logout")
def logout(request: Request, response: Response):
    _clean_auth_cookie(response, request)
    return {"ok": True}


@router.get("/api/auth/me", response_model=UserOut)
def me(current_user: Annotated[dict, Depends(get_current_user)]):
    return _user_out(current_user)
