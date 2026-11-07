"""
kotak_client.py — Kotak Neo (NeoAPI) session wrapper for the FnO desk,
keyed per user.

Each user stores their own consumer key in the `user_settings` table (see
routers/fno.py); this module keeps per-user clients in memory:
  • key-only client — built from the user's stored consumer key, serves
    expiries + option chain (Neo docs: these need only the key)
  • full session — connect(uid, key, mobile, ucc, totp, mpin) performs
    totp_login + totp_validate; cached until disconnect() or restart

neo_api_client is imported lazily everywhere so the whole app keeps working
when the package isn't installed or a user hasn't configured a key yet.
"""
from __future__ import annotations

import logging
import threading
from typing import Any

log = logging.getLogger(__name__)

_sessions: dict[str, Any] = {}      # uid → full TOTP/MPIN session client
_key_clients: dict[str, Any] = {}   # uid → consumer-key-only client
_lock = threading.Lock()


class KotakError(Exception):
    """Readable error for the API layer — message is user-safe."""


def package_installed() -> bool:
    try:
        import neo_api_client  # noqa: F401
        return True
    except Exception:
        return False


def _err_text(e: Exception) -> str:
    """Extract the readable message out of NeoAPI errors."""
    msg = str(e).strip()
    # SDK often raises with a JSON-ish body: {"stat":"Not_Ok","error":[{"message":...}]}
    if "message" in msg:
        try:
            import json
            body = json.loads(msg[msg.index("{"):])
            errs = body.get("error") or []
            if errs and isinstance(errs, list):
                msg = str(errs[0].get("message") or msg)
            elif body.get("errMsg"):
                msg = str(body["errMsg"])
        except Exception:
            pass
    return msg[:300]


def _make_client(consumer_key: str, environment: str = "prod") -> Any:
    from neo_api_client import NeoAPI
    return NeoAPI(consumer_key=consumer_key, environment=environment)


def _check(resp: Any, what: str) -> Any:
    """Raise KotakError when a Neo response reports Not_Ok."""
    if isinstance(resp, dict) and resp.get("stat") == "Not_Ok":
        errs = resp.get("error") or []
        msg = (
            errs[0].get("message", "") if errs and isinstance(errs, list) else ""
        ) or resp.get("errMsg") or resp.get("errmsg") or "request failed"
        raise KotakError(f"{what}: {msg}")
    return resp


def _market_client(uid: str, consumer_key: str, environment: str) -> Any:
    """Client for market data: the user's live session, else their key-only client."""
    if uid in _sessions:
        return _sessions[uid]
    if not consumer_key:
        raise KotakError(
            "No Kotak consumer key saved for your account — add it in FnO → Kotak API settings"
        )
    if uid not in _key_clients:
        try:
            _key_clients[uid] = _make_client(consumer_key, environment)
        except Exception as e:
            raise KotakError(f"Kotak Neo client init failed: {_err_text(e)}")
    return _key_clients[uid]


# ── Session (full login) ──────────────────────────────────────────────────────

def connect(uid: str, consumer_key: str, environment: str,
            mobile_number: str, ucc: str, totp: str, mpin: str) -> dict:
    """TOTP login + MPIN 2FA for this user. Raises KotakError with a readable message."""
    if not consumer_key:
        raise KotakError("Save your Kotak consumer key first (FnO → Kotak API settings)")
    try:
        c = _make_client(consumer_key, environment)
        c.totp_login(mobile_number=mobile_number, ucc=ucc, totp=totp)
        c.totp_validate(mpin=mpin)
    except Exception as e:
        raise KotakError(f"Kotak Neo login failed: {_err_text(e)}")
    with _lock:
        _sessions[uid] = c
        _key_clients[uid] = c          # session client also serves market data
    return {"connected": True}


def disconnect(uid: str) -> None:
    with _lock:
        c = _sessions.pop(uid, None)
        kc = _key_clients.get(uid)
        # keep the key-only client only if it isn't the session client
        if kc is c:
            _key_clients.pop(uid, None)
        if c is not None:
            try:
                c.logout()
            except Exception:
                pass


def drop_cached_client(uid: str) -> None:
    """Forget a user's cached key-only client (called after key change)."""
    with _lock:
        if uid in _sessions:
            return   # live session outranks the stored key until disconnect
        _key_clients.pop(uid, None)


def is_connected(uid: str) -> bool:
    return uid in _sessions


# ── Market data ───────────────────────────────────────────────────────────────

def expiries(uid: str, consumer_key: str, environment: str, underlying: str) -> list[str]:
    """Available option expiries (ISO dates) for an underlying."""
    try:
        resp = _market_client(uid, consumer_key, environment).expiries(
            exchange="nse_fo", underlying=underlying)
        _check(resp, "expiries")
    except KotakError:
        raise
    except Exception as e:
        raise KotakError(f"expiries: {_err_text(e)}")
    data = resp.get("data", resp) if isinstance(resp, dict) else {}
    exps = [str(e) for e in (data.get("expiries") or [])]
    if not exps:
        # The SDK logs API errors (e.g. 401 invalid consumer key) and returns
        # an empty result instead of raising — surface that as an error.
        raise KotakError(
            "Kotak Neo returned no expiries — your consumer key is likely invalid "
            "or lacks market-data access (backend log has the exact error)"
        )
    return exps


def option_chain(uid: str, consumer_key: str, environment: str,
                 underlying: str, expiry: str | None = None, count: int = 40) -> dict:
    """Raw option chain payload (data.call[] / data.put[] per Neo docs).

    `count` must be a multiple of 10 (Neo 400s otherwise); covers 40 calls
    + 40 puts around the ATM by default.
    """
    n = max(10, min(80, int(round((count or 40) / 10.0)) * 10))
    kwargs: dict[str, Any] = {
        "exchange": "nse_fo", "underlying": underlying,
        "instrument_type": "option", "count": n,
    }
    if expiry:
        kwargs["expiry"] = expiry
    try:
        resp = _market_client(uid, consumer_key, environment).option_chain(**kwargs)
        _check(resp, "option chain")
    except KotakError:
        raise
    except Exception as e:
        raise KotakError(f"option chain: {_err_text(e)}")
    if not isinstance(resp, dict) or not (resp.get("data") or resp.get("call") or resp.get("put")):
        raise KotakError(
            f"option chain: Kotak Neo returned no data for {underlying} — your consumer key "
            "is likely invalid or lacks market-data access (backend log has the exact error)"
        )
    return resp
