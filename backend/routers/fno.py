"""
/api/fno — FnO desk: Kotak Neo option chains, positioning analytics and
GenAI trade suggestions (suggestions only — no order placement).

Each user's Kotak consumer key is configured from the FnO page and stored
per-account in the `user_settings` table (Postgres when configured, legacy
SQLite otherwise), encrypted at rest with `secret_box` (login required to
save — the 'anon' bucket must never hold a secret). The key is returned only
in masked form; saving replaces it; deleting clears it.

NOTE: no `from __future__ import annotations` here — string annotations
break under slowapi's limiter wrapper (same gotcha as routers/auth.py).
"""
import asyncio
from datetime import datetime, timezone
from typing import Annotated, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

import cache
import fno_ai
import fno_analysis
import fno_strategies
import kotak_client
import secret_box
from database import get_conn
from db_postgres import get_pg, postgres_enabled
from ratelimit import limiter
from routers.auth import get_optional_user

router = APIRouter()

ANON_USER = "anon"


class ConnectIn(BaseModel):
    mobile_number: str = Field(min_length=8, max_length=20)
    ucc: str = Field(min_length=2, max_length=20)
    totp: str = Field(min_length=4, max_length=8)
    mpin: str = Field(min_length=4, max_length=8)


class ConfigIn(BaseModel):
    consumer_key: str = Field(min_length=8, max_length=200)
    environment: str = "prod"


class SuggestIn(BaseModel):
    underlying: str
    expiry: str | None = None
    risk_profile: str = "balanced"   # conservative | balanced | aggressive


class FindIn(BaseModel):
    underlyings: list[str] = []      # default: the index set
    expiry: str | None = None
    risk_profile: str = "balanced"


def _uid(user: Optional[dict]) -> str:
    return user["id"] if user else ANON_USER


def _mask(key: str) -> str:
    return f"••••{key[-4:]}" if len(key) >= 4 else "••••"


def _load_cfg(uid: str) -> dict:
    """user_settings row → {consumer_key, environment} (empty key when unset)."""
    if uid == ANON_USER:
        return {"consumer_key": "", "environment": "prod"}
    if postgres_enabled():
        with get_pg() as conn:
            row = conn.execute(
                "SELECT kotak_consumer_key, kotak_environment FROM user_settings WHERE user_id=%s",
                (uid,),
            ).fetchone()
    else:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT kotak_consumer_key, kotak_environment FROM user_settings WHERE user_id=?",
                (uid,),
            ).fetchone()
    stored = (row["kotak_consumer_key"] if row else "") or ""
    return {
        "consumer_key": secret_box.decrypt(stored) if stored else "",
        "environment": (row["kotak_environment"] if row else "prod") or "prod",
    }


def _save_cfg(uid: str, consumer_key: str, environment: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    stored = secret_box.encrypt(consumer_key) if consumer_key else ""
    if postgres_enabled():
        with get_pg() as conn:
            conn.execute(
                """
                INSERT INTO user_settings (user_id, kotak_consumer_key, kotak_environment, updated_at)
                VALUES (%s,%s,%s,%s)
                ON CONFLICT (user_id) DO UPDATE SET
                    kotak_consumer_key=EXCLUDED.kotak_consumer_key,
                    kotak_environment=EXCLUDED.kotak_environment,
                    updated_at=EXCLUDED.updated_at
                """,
                (uid, stored, environment, now),
            )
            conn.commit()
        return
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO user_settings (user_id, kotak_consumer_key, kotak_environment, updated_at)
            VALUES (?,?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET
                kotak_consumer_key=excluded.kotak_consumer_key,
                kotak_environment=excluded.kotak_environment,
                updated_at=excluded.updated_at
            """,
            (uid, stored, environment, now),
        )
        conn.commit()


def _cfg_updated_at(uid: str) -> str | None:
    if postgres_enabled():
        with get_pg() as conn:
            row = conn.execute(
                "SELECT updated_at FROM user_settings WHERE user_id=%s", (uid,)
            ).fetchone()
    else:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT updated_at FROM user_settings WHERE user_id=?", (uid,)
            ).fetchone()
    return row["updated_at"] if row else None


def _delete_cfg(uid: str) -> None:
    if postgres_enabled():
        with get_pg() as conn:
            conn.execute("DELETE FROM user_settings WHERE user_id=%s", (uid,))
            conn.commit()
        return
    with get_conn() as conn:
        conn.execute("DELETE FROM user_settings WHERE user_id=?", (uid,))
        conn.commit()


def _underlying(value: str) -> str:
    u = value.strip().upper()
    if not u or len(u) > 20:
        raise HTTPException(400, "Invalid underlying symbol")
    return u


def _require_key(user: Optional[dict]) -> tuple[str, dict]:
    """(uid, cfg) for a user with a saved key; raises a clean 503 otherwise."""
    uid = _uid(user)
    cfg = _load_cfg(uid)
    if not cfg["consumer_key"]:
        raise HTTPException(
            503,
            "No Kotak consumer key saved for your account — add it under FnO → Kotak API settings"
            + ("" if user else " (login required)"),
        )
    return uid, cfg


async def _chain_and_analysis(uid: str, cfg: dict, underlying: str,
                              expiry: str | None) -> tuple[dict, dict]:
    key = f"fno-chain:{uid}:{underlying}:{expiry or 'nearest'}"
    cached = cache.get(key)
    if cached is not None:
        return cached["chain"], cached["analysis"]

    try:
        raw = await asyncio.to_thread(
            kotak_client.option_chain, uid, cfg["consumer_key"], cfg["environment"],
            underlying, expiry, 40,
        )
    except kotak_client.KotakError as e:
        raise HTTPException(503, str(e))
    chain = fno_analysis.normalise_chain(raw, underlying, expiry)
    if not chain["strikes"]:
        raise HTTPException(404, f"No option-chain data returned for {underlying}")
    analysis = fno_analysis.analyse(chain)
    if analysis.get("error"):
        raise HTTPException(404, analysis["error"])
    cache.set(key, {"chain": chain, "analysis": analysis}, ttl=120)
    return chain, analysis


# ── Config (per-account) ─────────────────────────────────────────────────────

@router.get("/api/fno/status")
async def fno_status(user: Annotated[Optional[dict], Depends(get_optional_user)]):
    uid, cfg = _uid(user), _load_cfg(_uid(user))
    return {
        "logged_in": user is not None,
        "has_key": bool(cfg["consumer_key"]),
        "masked_key": _mask(cfg["consumer_key"]) if cfg["consumer_key"] else None,
        "environment": cfg["environment"],
        "connected": kotak_client.is_connected(uid),
        "package_installed": kotak_client.package_installed(),
        "index_underlyings": fno_analysis.INDEX_UNDERLYINGS,
        "stock_underlyings": fno_analysis.STOCK_UNDERLYINGS,
    }


@router.get("/api/fno/config")
async def fno_get_config(user: Annotated[Optional[dict], Depends(get_optional_user)]):
    if not user:
        return {"logged_in": False, "has_key": False, "masked_key": None,
                "environment": "prod", "updated_at": None}
    cfg = _load_cfg(_uid(user))
    return {
        "logged_in": True,
        "has_key": bool(cfg["consumer_key"]),
        "masked_key": _mask(cfg["consumer_key"]) if cfg["consumer_key"] else None,
        "environment": cfg["environment"],
        "updated_at": _cfg_updated_at(_uid(user)),
    }


@router.put("/api/fno/config")
@limiter.limit("10/minute")
async def fno_save_config(body: ConfigIn, request: Request,
                          user: Annotated[Optional[dict], Depends(get_optional_user)]):
    if not user:
        raise HTTPException(401, "Login required — your Kotak key is stored per account")
    env = body.environment if body.environment in ("prod", "uat") else "prod"
    uid = _uid(user)
    try:
        _save_cfg(uid, body.consumer_key.strip(), env)
    except secret_box.EncryptionKeyUnavailable as e:
        raise HTTPException(503, str(e))
    kotak_client.drop_cached_client(uid)
    # Chain/suggest caches for THIS user may hold data fetched with an old key
    # — drop only this user's entries, not every cached response in the app.
    for prefix in (f"fno-chain:{uid}:", f"fno-expiries:{uid}:", f"fno-suggest:{uid}:"):
        cache.clear_prefix(prefix)
    return {"saved": True, "masked_key": _mask(body.consumer_key.strip()), "environment": env}


@router.delete("/api/fno/config")
async def fno_delete_config(user: Annotated[Optional[dict], Depends(get_optional_user)]):
    if not user:
        raise HTTPException(401, "Login required")
    uid = _uid(user)
    kotak_client.disconnect(uid)
    kotak_client.drop_cached_client(uid)
    _delete_cfg(uid)
    for prefix in (f"fno-chain:{uid}:", f"fno-expiries:{uid}:", f"fno-suggest:{uid}:"):
        cache.clear_prefix(prefix)
    return {"saved": False}


# ── Session (full login) ─────────────────────────────────────────────────────

@router.post("/api/fno/connect")
@limiter.limit("5/minute")
async def fno_connect(body: ConnectIn, request: Request,
                      user: Annotated[Optional[dict], Depends(get_optional_user)]):
    if not user:
        raise HTTPException(401, "Login required to open a Kotak session")
    uid, cfg = _require_key(user)
    try:
        return await asyncio.to_thread(
            kotak_client.connect, uid, cfg["consumer_key"], cfg["environment"],
            body.mobile_number.strip(), body.ucc.strip().upper(),
            body.totp.strip(), body.mpin.strip(),
        )
    except kotak_client.KotakError as e:
        raise HTTPException(400, str(e))


@router.post("/api/fno/disconnect")
async def fno_disconnect(user: Annotated[Optional[dict], Depends(get_optional_user)]):
    await asyncio.to_thread(kotak_client.disconnect, _uid(user))
    return {"connected": False}


# ── Market data ──────────────────────────────────────────────────────────────

@router.get("/api/fno/expiries")
async def fno_expiries(underlying: str,
                       user: Annotated[Optional[dict], Depends(get_optional_user)]):
    u = _underlying(underlying)
    uid, cfg = _require_key(user)
    key = f"fno-expiries:{uid}:{u}"
    if (cached := cache.get(key)) is not None:
        return cached
    try:
        exps = await asyncio.to_thread(
            kotak_client.expiries, uid, cfg["consumer_key"], cfg["environment"], u)
    except kotak_client.KotakError as e:
        raise HTTPException(503, str(e))
    out = {"underlying": u, "expiries": exps}
    cache.set(key, out, ttl=1800)
    return out


@router.get("/api/fno/chain")
async def fno_chain(user: Annotated[Optional[dict], Depends(get_optional_user)],
                    underlying: str, expiry: str | None = None):
    u = _underlying(underlying)
    uid, cfg = _require_key(user)
    chain, _ = await _chain_and_analysis(uid, cfg, u, expiry)
    return chain


@router.get("/api/fno/analysis")
async def fno_analysis_ep(user: Annotated[Optional[dict], Depends(get_optional_user)],
                          underlying: str, expiry: str | None = None):
    u = _underlying(underlying)
    uid, cfg = _require_key(user)
    chain, analysis = await _chain_and_analysis(uid, cfg, u, expiry)
    return {
        "underlying": u,
        "expiry": chain["expiry"],
        "lot_size": chain["lot_size"],
        "spot_est": chain["spot_est"],
        "strikes": chain["strikes"],
        **analysis,
    }


# ── Strategy finder (scan underlyings → best-fit option strategy) ────────────

@router.post("/api/fno/find-strategy")
@limiter.limit("6/minute")
async def fno_find_strategy(body: FindIn, request: Request,
                            user: Annotated[Optional[dict], Depends(get_optional_user)]):
    uid, cfg = _require_key(user)
    risk = body.risk_profile if body.risk_profile in ("conservative", "balanced", "aggressive") else "balanced"

    unds = [u.strip().upper() for u in body.underlyings if u and u.strip()][:8]
    if not unds:
        unds = list(fno_analysis.INDEX_UNDERLYINGS[:5])

    out: list[dict] = []
    for u in unds:
        try:
            chain, analysis = await _chain_and_analysis(uid, cfg, u, body.expiry)
            strat = fno_strategies.best_strategy(chain, analysis, risk)
            item = {
                "underlying": u,
                "expiry": chain.get("expiry"),
                "spot": chain.get("spot"),
                "spot_est": chain.get("spot_est"),
                "lot_size": chain.get("lot_size"),
                "sentiment": analysis.get("sentiment"),
                "sentiment_score": analysis.get("sentiment_score"),
                "pcr_oi": analysis.get("pcr_oi"),
                "max_pain": analysis.get("max_pain"),
                "strategy": strat,
            }
            if strat is None:
                item["note"] = fno_strategies.no_setup_note(analysis, risk)
            out.append(item)
        except HTTPException as e:
            out.append({"underlying": u, "error": e.detail})
        except Exception as e:
            out.append({"underlying": u, "error": f"scan failed: {e}"})
        if len(unds) > 1:
            await asyncio.sleep(0.4)   # pace Neo calls across underlyings

    with_strats = [r for r in out if r.get("strategy")]
    without = [r for r in out if not r.get("strategy")]
    with_strats.sort(key=lambda r: abs(r.get("sentiment_score") or 0), reverse=True)
    return {"results": with_strats + without, "risk_profile": risk, "scanned": len(out)}


# ── GenAI suggestions ────────────────────────────────────────────────────────

@router.post("/api/fno/suggest")
@limiter.limit("10/minute")
async def fno_suggest(body: SuggestIn, request: Request,
                      user: Annotated[Optional[dict], Depends(get_optional_user)]):
    u = _underlying(body.underlying)
    uid, cfg = _require_key(user)
    risk = body.risk_profile if body.risk_profile in ("conservative", "balanced", "aggressive") else "balanced"

    key = f"fno-suggest:{uid}:{u}:{body.expiry or 'nearest'}:{risk}"
    if (cached := cache.get(key)) is not None:
        return cached

    chain, analysis = await _chain_and_analysis(uid, cfg, u, body.expiry)
    try:
        suggestion = await fno_ai.suggest(u, chain["expiry"] or "", analysis, chain, risk)
    except Exception as e:
        raise HTTPException(502, f"AI suggestion failed: {e}")
    out = {
        "underlying": u,
        "expiry": chain["expiry"],
        "spot_est": chain["spot_est"],
        "lot_size": chain["lot_size"],
        "sentiment": analysis.get("sentiment"),
        "sentiment_score": analysis.get("sentiment_score"),
        **fno_ai.to_dict(suggestion),
    }
    cache.set(key, out, ttl=300)
    return out
