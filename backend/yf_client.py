"""
yf_client.py — rate-limit-safe yfinance wrapper for TradeAssist

Strategy:
  1. curl_cffi Chrome session  → passes Yahoo TLS fingerprint check
  2. asyncio.Semaphore(5)      → cap concurrent Yahoo calls
  3. Adaptive throttle         → 0.4s between calls, back off on 429
  4. Symbol fallback           → .NS → .BO → bare → fail
  5. Async retry loops         → 429 cooldowns sleep outside the semaphore,
                                 so a cooling request never blocks other slots
  6. Jitter on retry           → prevents thundering-herd on server restart
"""
import asyncio
import logging
import time
import random
from typing import Any

import pandas as pd

log = logging.getLogger(__name__)

# ── curl_cffi Chrome session ───────────────────────────────────────────────
try:
    from curl_cffi import requests as cffi_requests
    _SESSION = cffi_requests.Session(impersonate="chrome110")
    _YF_SESSION = _SESSION   # alias used by cashflow endpoint
    log.info("[yfc] curl_cffi Chrome110 session ready")
except Exception as e:
    _SESSION = None
    _YF_SESSION = None
    log.warning(f"[yfc] curl_cffi unavailable ({e}), using default requests")

# ── Rate-limit config ──────────────────────────────────────────────────────
MAX_RETRIES  = 3
BASE_DELAY   = 4.0     # first retry delay (seconds)
INTER_DELAY  = 0.4     # minimum gap between any two Yahoo calls

_last_call_time: float = 0.0
_backoff_until:  float = 0.0  # global cooldown after a 429
_throttle_lock = None         # threading.Lock, created lazily


def _get_lock():
    global _throttle_lock
    if _throttle_lock is None:
        import threading
        _throttle_lock = threading.Lock()
    return _throttle_lock


def _throttle():
    global _last_call_time, _backoff_until
    with _get_lock():
        now = time.monotonic()
        # Respect global backoff from a 429
        wait = max(_backoff_until - now, INTER_DELAY - (now - _last_call_time))
        if wait > 0:
            time.sleep(wait + random.uniform(0, 0.2))
        _last_call_time = time.monotonic()


def _is_429(exc: Exception) -> bool:
    s = str(exc).lower()
    return "429" in s or "too many requests" in s or "rate limit" in s


def _is_not_found(exc: Exception) -> bool:
    s = str(exc).lower()
    return "404" in s or "not found" in s or "no data found" in s or "delisted" in s


# ── Ticker alias map — renamed/rebranded stocks ───────────────────────────
# When Yahoo Finance drops an old symbol, map it to the current one here.
TICKER_ALIASES: dict[str, str] = {
    "ZOMATO.NS": "ETERNAL.NS",
    "ZOMATO.BO": "ETERNAL.BO",
    "ZOMATO":    "ETERNAL",
}

def resolve_ticker(symbol: str) -> str:
    """Return canonical ticker, resolving any known aliases."""
    return TICKER_ALIASES.get(symbol.upper().strip(), symbol.upper().strip())


# ── Symbol fallback chain ──────────────────────────────────────────────────
def _fallback_symbols(symbol: str) -> list[str]:
    """Return ordered list of symbols to try: .NS → .BO → bare → original."""
    sym = symbol.upper().strip()
    candidates = [sym]
    base = sym.replace(".NS", "").replace(".BO", "")
    if sym.endswith(".NS"):
        candidates = [sym, f"{base}.BO", base]
    elif sym.endswith(".BO"):
        candidates = [sym, f"{base}.NS", base]
    elif "." not in sym:
        if sym.startswith("^"):        # index symbols are never suffixed
            candidates = [sym]
        else:
            candidates = [f"{sym}.NS", f"{sym}.BO", sym]
    # Deduplicate preserving order
    seen, out = set(), []
    for c in candidates:
        if c not in seen:
            seen.add(c); out.append(c)
    return out


# ── yfinance ticker factory ────────────────────────────────────────────────
def _ticker(symbol: str):
    import yfinance as yf
    if _SESSION is not None:
        return yf.Ticker(symbol, session=_SESSION)
    return yf.Ticker(symbol)


# ── Single-attempt fetch primitives (run in a worker thread) ───────────────
# Each returns the payload, or None for an empty/stub response. Exceptions
# propagate to the async retry loop, which decides whether to retry.

def _get_info(sym: str) -> dict | None:
    info = _ticker(sym).info or {}
    if info and len(info) > 5 and (
        info.get("regularMarketPrice") or info.get("currentPrice") or
        info.get("longName") or info.get("shortName")
    ):
        info["_resolved_symbol"] = sym
        return info
    return None


def _get_history(sym: str, period: str, interval: str) -> pd.DataFrame | None:
    hist = _ticker(sym).history(period=period, interval=interval)
    if hist is not None and not hist.empty:
        return hist
    return None


def _get_financials(sym: str) -> tuple[Any, Any] | None:
    t = _ticker(sym)
    ann = t.financials
    qtr = t.quarterly_financials
    if ann is not None and not ann.empty:
        return ann, qtr
    return None


def _get_news(sym: str) -> list | None:
    news = _ticker(sym).news or []
    return news if news else None


def _get_holdings(sym: str) -> dict:
    t = _ticker(sym)
    return {
        "major": t.major_holders,
        "inst":  t.institutional_holders,
        "mf":    t.mutualfund_holders,
    }


def _get_cashflow(sym: str) -> tuple | None:
    t = _ticker(sym)
    cf_ann  = t.cashflow
    cf_qtr  = t.quarterly_cashflow
    is_ann  = t.income_stmt
    is_qtr  = t.quarterly_income_stmt
    if cf_ann is not None and not cf_ann.empty:
        return cf_ann, cf_qtr, is_ann, is_qtr
    return None


# ── Semaphore — cap concurrent Yahoo calls ────────────────────────────────
_sem: asyncio.Semaphore | None = None

def _get_sem() -> asyncio.Semaphore:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(5)
    return _sem


async def _run_fetch(symbol: str, call, name: str):
    """
    Try fallback symbols with retries on 429.

    Throttle + network call happen in a worker thread, but the semaphore is
    only held for the network call itself — 429 backoff sleeps asynchronously
    WITHOUT holding a slot, so cooling requests never starve the other four.
    """
    global _backoff_until
    for sym in _fallback_symbols(symbol):
        for attempt in range(MAX_RETRIES + 1):
            await asyncio.to_thread(_throttle)
            try:
                async with _get_sem():
                    res = await asyncio.to_thread(call, sym)
                if res is not None:
                    return res
                log.warning(f"[yfc] empty {name} for {sym}")
                break   # stub/empty — try next fallback symbol
            except Exception as exc:
                if _is_429(exc):
                    delay = BASE_DELAY * (2 ** attempt) + random.uniform(1, 3)
                    _backoff_until = time.monotonic() + delay
                    log.warning(f"[yfc] 429 {name}/{sym}, cooling {delay:.1f}s")
                    await asyncio.sleep(delay)   # async: does NOT hold the semaphore
                elif _is_not_found(exc):
                    log.warning(f"[yfc] not found {name}: {sym}, trying next")
                    break
                else:
                    log.warning(f"[yfc] {name}/{sym} failed: {exc}")
                    break
    return None


# ── Async wrappers ─────────────────────────────────────────────────────────

async def fetch_info(symbol: str) -> dict:
    symbol = resolve_ticker(symbol)
    return await _run_fetch(symbol, _get_info, "info") or {}


async def fetch_history(symbol: str, period: str = "1y", interval: str = "1d") -> pd.DataFrame:
    symbol = resolve_ticker(symbol)
    res = await _run_fetch(
        symbol, lambda sym: _get_history(sym, period, interval), f"history({period},{interval})"
    )
    return res if res is not None else pd.DataFrame()


async def fetch_financials(symbol: str) -> tuple[Any, Any]:
    symbol = resolve_ticker(symbol)
    res = await _run_fetch(symbol, _get_financials, "financials")
    return res if res is not None else (None, None)


async def fetch_news(symbol: str) -> list:
    symbol = resolve_ticker(symbol)
    return await _run_fetch(symbol, _get_news, "news") or []


async def fetch_holdings(symbol: str) -> dict:
    symbol = resolve_ticker(symbol)
    res = await _run_fetch(symbol, _get_holdings, "holdings")
    return res if res is not None else {"major": None, "inst": None, "mf": None}


async def fetch_cashflow_statements(symbol: str) -> tuple:
    """Returns (cf_annual, cf_quarterly, income_annual, income_quarterly)."""
    symbol = resolve_ticker(symbol)
    res = await _run_fetch(symbol, _get_cashflow, "cashflow")
    return res if res is not None else (None, None, None, None)
