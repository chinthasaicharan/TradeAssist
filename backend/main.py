import os
import re
import math
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv

# Load backend/.env BEFORE importing app modules: database.DB_PATH, auth.SECRET_KEY
# and other settings are resolved at import time.
load_dotenv(Path(__file__).with_name(".env"))

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from routers import search, market, insights, chat, trades, strategies, auth, sectors, fno
from database import init_db
from db_postgres import init_postgres
from ratelimit import limiter


# ── Custom JSON serialiser — converts nan/inf/-inf → null ─────────────────
def _sanitise(obj):
    """Recursively replace non-finite floats with None so json.dumps never crashes."""
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if isinstance(obj, dict):
        return {k: _sanitise(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitise(v) for v in obj]
    return obj


class SafeJSONResponse(JSONResponse):
    def render(self, content) -> bytes:
        import json
        return json.dumps(_sanitise(content), ensure_ascii=False).encode("utf-8")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    try:
        init_postgres()          # no-op when DATABASE_URL is unset
    except Exception as e:
        logging.warning("Postgres init failed (auth will 503 until reachable): %s", e)
    await search.startup_load()
    yield


app = FastAPI(
    title="TradeAssist API",
    version="1.0.0",
    lifespan=lifespan,
    default_response_class=SafeJSONResponse,   # ← sanitise every response
)
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

frontend_origin = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173").strip().rstrip("/")

# Build allowed origins list — explicit local dev + configured frontend origin
allowed_origins = list(dict.fromkeys([
    "http://localhost:5173",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:3000",
    frontend_origin,
]))

# Vercel preview deployments are only trusted when explicitly opted in;
# production should pin its exact origin via FRONTEND_ORIGIN.
allow_vercel_previews = os.getenv("ALLOW_VERCEL_PREVIEWS", "").strip().lower() in ("1", "true", "yes")
_VERCEL_PREVIEW_RE = re.compile(r"https://[a-z0-9-]+\.vercel\.app")
_ALLOWED_ORIGINS = set(allowed_origins)


def _origin_allowed(origin: str) -> bool:
    if origin in _ALLOWED_ORIGINS:
        return True
    return bool(allow_vercel_previews and _VERCEL_PREVIEW_RE.fullmatch(origin))


@app.middleware("http")
async def csrf_origin_guard(request: Request, call_next):
    """
    Cookie auth needs SameSite=None cross-site (Vercel → Render), so reject
    unsafe requests carrying a session cookie unless they come from an
    allowed Origin. Requests using Authorization: Bearer are not CSRF-able.
    """
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        has_cookie = auth.AUTH_COOKIE in request.cookies
        uses_bearer = request.headers.get("authorization", "").lower().startswith("bearer ")
        if has_cookie and not uses_bearer:
            origin = request.headers.get("origin", "")
            if not origin or not _origin_allowed(origin):
                return JSONResponse(status_code=403, content={"detail": "Cross-site request blocked"})
    return await call_next(request)


app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_origin_regex=r"https://[a-z0-9-]+\.vercel\.app" if allow_vercel_previews else None,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(search.router)
app.include_router(market.router)
app.include_router(insights.router)
app.include_router(chat.router)
app.include_router(trades.router)
app.include_router(strategies.router)
app.include_router(sectors.router)
app.include_router(fno.router)
app.include_router(auth.router)


@app.get("/health")
async def health():
    return {"status": "ok"}
